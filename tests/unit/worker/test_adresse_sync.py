"""Unit tests for the periodic adresse synchronization Procrastinate task."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from procrastinate.exceptions import AlreadyEnqueued
import pytest

from app.worker.app import procrastinate_app
import app.worker.tasks.adresse_sync as task_module
from app.worker.tasks.adresse_sync import (
    ADRESSE_SYNC_LOCK,
    defer_sync_adresses,
    sync_adresses_periodic,
)


TASK_NAME = "app.worker.tasks.adresse_sync.sync_adresses_periodic"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def test_sync_adresses_periodic_runs_shared_service():
    """GIVEN a worker session
    WHEN the periodic task runs
    THEN it calls the shared adresse sync service and returns its stats."""
    session = AsyncMock()
    stats = {"referenced_total": 3, "deleted_unreferenced": 5}

    with (
        patch(
            "app.worker.tasks.adresse_sync.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(
            "app.worker.tasks.adresse_sync.adresse_service.sync_adresses",
            AsyncMock(return_value=stats),
        ) as mock_sync,
    ):
        result = await sync_adresses_periodic(timestamp=1234567890)

    assert result == stats
    mock_sync.assert_awaited_once_with(session)


def test_periodic_task_uses_the_queueing_and_execution_locks():
    """GIVEN the periodic registry of the procrastinate app
    WHEN the periodic adresse sync task is read
    THEN it is configured with the same lock and queueing lock."""
    periodic = procrastinate_app.periodic_registry.periodic_tasks[(TASK_NAME, "")]

    assert periodic.configure_kwargs == {
        "lock": ADRESSE_SYNC_LOCK,
        "queueing_lock": ADRESSE_SYNC_LOCK,
    }


def test_task_has_no_automatic_retry_that_could_collide_with_its_replacement():
    """GIVEN the adresse sync task registered in the procrastinate app
    WHEN its retry strategy is read
    THEN it has none: an automatic retry could collide with its replacement."""
    assert procrastinate_app.tasks[TASK_NAME].retry_strategy is None


async def test_defer_uses_the_same_locks_as_the_periodic_task():
    """GIVEN the periodic adresse sync task
    WHEN a refresh is deferred
    THEN the deferred job carries the same lock and queueing lock, a zero
    schedule, the timestamp and a first attempt."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(return_value=42)

    with patch.object(
        task_module.sync_adresses_periodic, "configure", return_value=configured
    ) as configure:
        assert await defer_sync_adresses(timestamp=1234567890) == (42, False)

    configure.assert_called_once_with(
        lock=ADRESSE_SYNC_LOCK,
        queueing_lock=ADRESSE_SYNC_LOCK,
        schedule_in={"seconds": 0},
    )
    configured.defer_async.assert_awaited_once_with(timestamp=1234567890, attempt=0)


async def test_independent_handoffs_reset_the_retry_attempt():
    """GIVEN two handoffs deferred one after the other
    WHEN each one is deferred
    THEN both start again at attempt 0."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(side_effect=[1, 2])

    with patch.object(
        task_module.sync_adresses_periodic, "configure", return_value=configured
    ):
        assert await defer_sync_adresses(timestamp=1) == (1, False)
        assert await defer_sync_adresses(timestamp=2) == (2, False)

    assert [
        call.kwargs["attempt"] for call in configured.defer_async.await_args_list
    ] == [0, 0]


async def test_defer_reports_an_already_waiting_refresh():
    """GIVEN a refresh already waiting in the todo queue
    WHEN a new one is deferred
    THEN the waiting job is returned and reported as already queued."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(side_effect=AlreadyEnqueued)
    existing = MagicMock(
        id=42,
        task_name=TASK_NAME,
        task_kwargs={"handoff_key": None, "attempt": 0},
    )
    list_jobs = AsyncMock(return_value=[existing])

    with (
        patch.object(
            task_module.sync_adresses_periodic, "configure", return_value=configured
        ),
        patch.object(
            task_module.procrastinate_app.job_manager,
            "list_jobs_async",
            list_jobs,
        ),
    ):
        assert await defer_sync_adresses(timestamp=1234567890) == (42, True)

    list_jobs.assert_awaited_once_with(queueing_lock=ADRESSE_SYNC_LOCK, status="todo")


async def test_failure_queues_a_delayed_replacement_before_reraising():
    """GIVEN a periodic run whose adresse sync fails
    WHEN the task runs its first attempt
    THEN it queues a replacement one attempt later, delayed, and re-raises."""
    session = AsyncMock()
    error = RuntimeError("cache unavailable")
    replacement = AsyncMock(return_value=(42, False))

    with (
        patch(
            "app.worker.tasks.adresse_sync.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(
            "app.worker.tasks.adresse_sync.adresse_service.sync_adresses",
            AsyncMock(side_effect=error),
        ),
        patch.object(task_module, "defer_sync_adresses", replacement),
        pytest.raises(RuntimeError, match="cache unavailable"),
    ):
        await sync_adresses_periodic(timestamp=1234567890, attempt=0)

    replacement.assert_awaited_once_with(
        timestamp=1234567890,
        attempt=1,
        schedule_in_seconds=60,
    )


async def test_last_attempt_does_not_queue_another_replacement():
    """GIVEN a periodic run whose adresse sync fails on its last attempt
    WHEN the task runs
    THEN it re-raises without queueing another replacement."""
    session = AsyncMock()
    replacement = AsyncMock(return_value=(42, False))

    with (
        patch(
            "app.worker.tasks.adresse_sync.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(
            "app.worker.tasks.adresse_sync.adresse_service.sync_adresses",
            AsyncMock(side_effect=RuntimeError("still unavailable")),
        ),
        patch.object(task_module, "defer_sync_adresses", replacement),
        pytest.raises(RuntimeError, match="still unavailable"),
    ):
        await sync_adresses_periodic(timestamp=1234567890, attempt=2)

    replacement.assert_not_awaited()
