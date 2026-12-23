"""Unit tests for the periodic DJU refresh task and its startup bootstrap."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from procrastinate.exceptions import AlreadyEnqueued
import pytest

from app.worker.tasks import dju_refresh as task_module
from app.worker.tasks.dju_refresh import bootstrap_dju_refresh, refresh_dju


_MODULE = "app.worker.tasks.dju_refresh"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def test_task_runs_the_refresh_service_with_a_worker_session():
    """GIVEN a worker session
    WHEN the periodic task runs
    THEN it calls the refresh service on that session and returns its result."""
    session = AsyncMock()
    result = {"station_months_refreshed": 24, "factor_rows": 13}
    with (
        patch(
            f"{_MODULE}.require_session_factory", return_value=_session_factory(session)
        ),
        patch(
            f"{_MODULE}.dju_refresh_service.refresh_dju", AsyncMock(return_value=result)
        ) as service,
    ):
        assert await refresh_dju(timestamp=1) == result
    service.assert_awaited_once_with(session)


async def test_bootstrap_defers_the_first_refresh_only():
    """GIVEN no refresh job ever succeeded, then one that did
    WHEN the worker bootstraps
    THEN a refresh is queued the first time only."""
    with (
        patch(
            f"{_MODULE}.has_succeeded_or_pending",
            AsyncMock(side_effect=[False, True]),
        ),
        patch(f"{_MODULE}.defer_dju_refresh", AsyncMock(return_value=True)) as defer,
    ):
        assert await bootstrap_dju_refresh(timestamp=42) is True
        assert await bootstrap_dju_refresh(timestamp=43) is False
    defer.assert_awaited_once_with(timestamp=42)


async def test_defer_reports_an_already_queued_refresh():
    """GIVEN a refresh already waiting under the queueing lock
    WHEN another one is deferred
    THEN it is reported as not queued instead of raising."""
    configured = AsyncMock()
    configured.defer_async = AsyncMock(side_effect=AlreadyEnqueued())
    with patch.object(task_module.refresh_dju, "configure", return_value=configured):
        assert await task_module.defer_dju_refresh(timestamp=1) is False


def _job(status):
    job = MagicMock()
    job.status = status
    return job


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], False),
        (["failed"], False),
        (["failed", "failed"], False),
        (["succeeded"], True),
        (["failed", "todo"], True),
        (["doing"], True),
    ],
)
async def test_has_succeeded_or_pending_ignores_failed_jobs(statuses, expected):
    """GIVEN the jobs of the task with these statuses
    WHEN the bootstrap asks whether a refresh succeeded or is pending
    THEN failed jobs alone (reaped, or out of retries) do not count."""
    with patch(
        f"{_MODULE}.procrastinate_app.job_manager.list_jobs_async",
        AsyncMock(return_value=[_job(status) for status in statuses]),
    ) as list_jobs:
        assert await task_module.has_succeeded_or_pending() is expected
    list_jobs.assert_awaited_once_with(task=refresh_dju.name)


async def test_defer_shares_the_execution_and_queueing_locks():
    """GIVEN the manual or bootstrap deferral
    WHEN a refresh is queued
    THEN it carries the execution lock as well as the queueing lock, so two
    refreshes never run at the same time."""
    configured = AsyncMock()
    configured.defer_async = AsyncMock()
    with patch.object(
        task_module.refresh_dju, "configure", return_value=configured
    ) as configure:
        assert await task_module.defer_dju_refresh(timestamp=1) is True
    configure.assert_called_once_with(
        lock=task_module.DJU_REFRESH_LOCK, queueing_lock=task_module.DJU_REFRESH_LOCK
    )


def test_periodic_schedule_shares_the_locks_and_retries_every_ten_minutes():
    """GIVEN the periodic registration of the refresh
    WHEN its options are read
    THEN the cron shares both locks and the retries wait ten minutes each."""
    periodic = next(
        p
        for p in task_module.procrastinate_app.periodic_registry.periodic_tasks.values()
        if p.task is refresh_dju
    )
    assert periodic.configure_kwargs == {
        "lock": task_module.DJU_REFRESH_LOCK,
        "queueing_lock": task_module.DJU_REFRESH_LOCK,
    }
    strategy = refresh_dju.retry_strategy
    assert strategy.max_attempts == task_module.DJU_REFRESH_RETRY_ATTEMPTS
    # A fixed wait: no exponential base, which would reach days by the third attempt
    assert (strategy.wait, strategy.linear_wait, strategy.exponential_wait) == (
        task_module.DJU_REFRESH_RETRY_WAIT_SECONDS,
        0,
        0,
    )
