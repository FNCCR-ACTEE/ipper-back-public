"""Unit tests for the periodic external data-diff drain task.

Registration (queue, queueing lock, cron) is asserted on the real
``procrastinate_app``: a task that is not registered — or registered without
the shared lock — would silently never run, or run twice.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from app.core.settings import get_rnb_referentiel_settings
from app.exceptions.referentiel import ReferentielWriteTransientError
from app.worker.app import procrastinate_app
import app.worker.tasks.data_diff_external as task_module
from app.worker.tasks.data_diff_external import (
    DATA_DIFF_EXTERNAL_LOCK,
    DATA_DIFF_EXTERNAL_QUEUE,
    DATA_DIFF_EXTERNAL_RETRY,
    drain_external_diffs_periodic,
)


TASK_NAME = "app.worker.tasks.data_diff_external.drain_external_diffs_periodic"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


class TestRegistration:
    def test_the_module_is_imported_by_the_worker(self):
        assert "app.worker.tasks.data_diff_external" in procrastinate_app.import_paths

    def test_the_task_is_registered_on_its_own_queue(self):
        task = procrastinate_app.tasks[TASK_NAME]
        assert task.queue == DATA_DIFF_EXTERNAL_QUEUE == "data-diff-external"

    def test_the_periodic_schedule_uses_the_configured_cron_and_the_shared_lock(self):
        periodic = procrastinate_app.periodic_registry.periodic_tasks[(TASK_NAME, "")]
        assert periodic.cron == get_rnb_referentiel_settings().data_diff_external_cron
        assert periodic.configure_kwargs == {
            # the queueing lock only guards *queued* passes (unique index on
            # `todo`), so the execution lock is taken too: a cron tick must not
            # join a manual pass already running on another worker slot.
            "queueing_lock": DATA_DIFF_EXTERNAL_LOCK,
            "lock": DATA_DIFF_EXTERNAL_LOCK,
        }

    def test_only_transient_write_failures_are_retried(self):
        assert DATA_DIFF_EXTERNAL_RETRY.retry_exceptions == [
            ReferentielWriteTransientError
        ]
        assert DATA_DIFF_EXTERNAL_RETRY.max_attempts == 3


class TestTaskRun:
    async def test_runs_the_shared_service_and_returns_its_counters(self):
        session = AsyncMock()
        run_result = {"enabled": True, "claimed": 3, "written": 3}

        with (
            patch(
                "app.worker.tasks.data_diff_external.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.external_service,
                "drain_external_diffs",
                AsyncMock(return_value=run_result),
            ) as mock_drain,
        ):
            result = await drain_external_diffs_periodic(timestamp=1_700_000_000)

        assert result == run_result
        mock_drain.assert_awaited_once_with(session)

    async def test_a_disabled_drain_still_goes_through_the_service(self):
        """The kill switch lives in the service: a manual run obeys it too."""
        session = AsyncMock()
        disabled = {"enabled": False, "claimed": 0}

        with (
            patch(
                "app.worker.tasks.data_diff_external.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.external_service,
                "drain_external_diffs",
                AsyncMock(return_value=disabled),
            ) as mock_drain,
        ):
            result = await drain_external_diffs_periodic(timestamp=1_700_000_000)

        assert result == disabled
        mock_drain.assert_awaited_once_with(session)

    async def test_a_transient_failure_propagates_so_procrastinate_retries(self):
        session = AsyncMock()
        failure = ReferentielWriteTransientError("statement timeout", code="57014")

        with (
            patch(
                "app.worker.tasks.data_diff_external.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.external_service,
                "drain_external_diffs",
                AsyncMock(side_effect=failure),
            ),
        ):
            try:
                await drain_external_diffs_periodic(timestamp=1_700_000_000)
            except ReferentielWriteTransientError as exc:
                assert exc is failure
            else:  # pragma: no cover - the assertion below is the real check
                raise AssertionError("the transient failure must be re-raised")
