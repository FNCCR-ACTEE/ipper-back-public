"""Unit tests for the generic admin task runner."""

from contextlib import asynccontextmanager
import inspect
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.services import (
    adoption_email as adoption_email_service,
    adresse as adresse_service,
    bdnb_adresse as bdnb_adresse_service,
    enedis_sync as enedis_sync_service,
    referentiel_adresse_sync as referentiel_adresse_sync_service,
)
from app.services.data_diff import external as data_diff_external_service
from app.worker.tasks.admin_task import TASK_REGISTRY, run_admin_task


def _session_factory_returning_run(run):
    """Build a session-factory mock whose execute resolves to ``run``."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = run

    session = AsyncMock()
    session.execute.return_value = result

    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory(), session


class TestTaskRegistry:
    def test_backfill_enedis_consents_maps_to_shared_sweep(self):
        """GIVEN the task registry
        WHEN the ``backfill_enedis_consents`` entry is read
        THEN it is the shared service sweep the periodic task runs."""
        assert (
            TASK_REGISTRY["backfill_enedis_consents"]
            is enedis_sync_service.backfill_all_consented_ops
        )

    def test_verify_enedis_pdls_maps_to_shared_sweep(self):
        """GIVEN the task registry
        WHEN the ``verify_enedis_pdls`` entry is read
        THEN it is the shared service sweep the periodic task runs."""
        assert (
            TASK_REGISTRY["verify_enedis_pdls"]
            is enedis_sync_service.verify_all_electricity_pdls
        )

    def test_sync_adresses_maps_to_shared_service(self):
        """GIVEN the task registry
        WHEN the ``sync_adresses`` entry is read
        THEN it is the shared service the periodic task runs."""
        assert TASK_REGISTRY["sync_adresses"] is adresse_service.sync_adresses

    def test_send_adoption_emails_maps_to_shared_sweep(self):
        """GIVEN the task registry
        WHEN the ``send_adoption_emails`` entry is read
        THEN it is the shared sweep the periodic task runs."""
        assert (
            TASK_REGISTRY["send_adoption_emails"]
            is adoption_email_service.run_adoption_emails
        )

    def test_sync_referentiel_adresse_maps_to_shared_service(self):
        """GIVEN the task registry
        WHEN the ``sync_referentiel_adresse`` entry is read
        THEN it is the service the periodic task runs, and it accepts the
        ``dry_run``, ``force`` and ``allow_mass_delete`` keyword arguments the
        manual endpoint forwards."""
        assert (
            TASK_REGISTRY["sync_referentiel_adresse"]
            is referentiel_adresse_sync_service.sync_referentiel_adresse
        )
        parameters = inspect.signature(
            TASK_REGISTRY["sync_referentiel_adresse"]
        ).parameters
        for name in ("dry_run", "force", "allow_mass_delete"):
            assert name in parameters

    def test_sync_referentiel_adresse_bdnb_maps_to_shared_service(self):
        """GIVEN the task registry
        WHEN the ``sync_referentiel_adresse_bdnb`` entry is read
        THEN it is the service the periodic task runs, and it accepts the
        ``force`` keyword argument the manual endpoint forwards."""
        assert (
            TASK_REGISTRY["sync_referentiel_adresse_bdnb"]
            is bdnb_adresse_service.sync_bdnb_adresse
        )
        assert (
            "force"
            in inspect.signature(
                TASK_REGISTRY["sync_referentiel_adresse_bdnb"]
            ).parameters
        )

    def test_drain_external_diffs_maps_to_shared_service(self):
        """GIVEN the task registry
        WHEN the ``drain_external_diffs`` entry is read
        THEN it is the shared service the periodic task runs, and it accepts
        the ``dry_run`` keyword argument the manual endpoint forwards."""
        assert (
            TASK_REGISTRY["drain_external_diffs"]
            is data_diff_external_service.drain_external_diffs
        )
        assert (
            "dry_run"
            in inspect.signature(TASK_REGISTRY["drain_external_diffs"]).parameters
        )


class TestRunAdminTask:
    async def test_sets_running_then_succeeded(self):
        """GIVEN a queued admin task run
        WHEN run_admin_task runs with a known task_name
        THEN it commits the running transition, calls the registered callable,
        and commits succeeded with the result."""
        run_id = str(uuid4())
        run = MagicMock()
        run.id = run_id
        run.status = WorkerJobStatusEnum.queued
        factory, session = _session_factory_returning_run(run)

        service_result = {"processed": 42}
        mock_service = AsyncMock(return_value=service_result)

        with (
            patch(
                "app.worker.tasks.admin_task.require_session_factory",
                return_value=factory,
            ),
            patch.dict(
                "app.worker.tasks.admin_task.TASK_REGISTRY",
                {"recompute_all_sites": mock_service},
            ),
        ):
            result = await run_admin_task(
                run_id=run_id, task_name="recompute_all_sites"
            )

        assert result == {"run_id": run_id, "status": "succeeded"}
        assert run.status == WorkerJobStatusEnum.succeeded
        assert run.result == service_result
        assert run.started_at is not None
        assert run.finished_at is not None
        mock_service.assert_awaited_once()
        # One commit for the running transition (visible to pollers),
        # one for the terminal state.
        assert session.commit.await_count == 2

    async def test_sets_failed_on_exception_and_raises(self):
        """GIVEN a queued admin task run
        WHEN the registered callable raises an exception
        THEN the transaction is rolled back, the run is re-loaded and marked
        failed with the error message, and the exception is re-raised."""
        run_id = str(uuid4())
        run = MagicMock()
        run.id = run_id
        run.status = WorkerJobStatusEnum.queued
        factory, session = _session_factory_returning_run(run)

        mock_service = AsyncMock(side_effect=ValueError("something went wrong"))

        with (
            patch(
                "app.worker.tasks.admin_task.require_session_factory",
                return_value=factory,
            ),
            patch.dict(
                "app.worker.tasks.admin_task.TASK_REGISTRY",
                {"recompute_all_sites": mock_service},
            ),
            pytest.raises(ValueError, match="something went wrong"),
        ):
            await run_admin_task(run_id=run_id, task_name="recompute_all_sites")

        assert run.status == WorkerJobStatusEnum.failed
        assert run.error == "something went wrong"
        assert run.finished_at is not None
        # The possibly-aborted transaction is rolled back before recording
        # the failure, and the row is re-selected on the clean transaction.
        session.rollback.assert_awaited_once()
        assert session.execute.await_count == 2
        assert session.commit.await_count == 2

    async def test_unknown_task_name_raises(self):
        """GIVEN a run_id
        WHEN task_name is not in TASK_REGISTRY
        THEN it raises ValueError immediately without touching the DB."""
        run_id = str(uuid4())

        with pytest.raises(ValueError, match="Unknown admin task: unknown_task"):
            await run_admin_task(run_id=run_id, task_name="unknown_task")

    async def test_missing_run_row_raises(self):
        """GIVEN a run_id that doesn't exist in the DB
        WHEN run_admin_task runs
        THEN it raises ValueError."""
        run_id = str(uuid4())
        factory, _ = _session_factory_returning_run(None)

        with (
            patch(
                "app.worker.tasks.admin_task.require_session_factory",
                return_value=factory,
            ),
            patch.dict(
                "app.worker.tasks.admin_task.TASK_REGISTRY",
                {"recompute_all_sites": AsyncMock()},
            ),
            pytest.raises(ValueError, match=f"AdminTaskRun not found: {run_id}"),
        ):
            await run_admin_task(run_id=run_id, task_name="recompute_all_sites")


class TestRunAdminTaskParams:
    async def test_params_are_forwarded_as_keyword_arguments(self):
        """GIVEN a queued run with params
        WHEN run_admin_task runs
        THEN the registered callable receives them as keyword arguments."""
        run_id = str(uuid4())
        run = MagicMock()
        run.id = run_id
        run.status = WorkerJobStatusEnum.queued
        factory, session = _session_factory_returning_run(run)
        mock_service = AsyncMock(return_value={"deferred": 0})

        with (
            patch(
                "app.worker.tasks.admin_task.require_session_factory",
                return_value=factory,
            ),
            patch.dict(
                "app.worker.tasks.admin_task.TASK_REGISTRY",
                {"verify_enedis_pdls": mock_service},
            ),
        ):
            await run_admin_task(
                run_id=run_id, task_name="verify_enedis_pdls", params={"force": True}
            )

        mock_service.assert_awaited_once_with(session, force=True)

    async def test_without_params_the_callable_gets_the_session_only(self):
        run_id = str(uuid4())
        run = MagicMock()
        run.id = run_id
        run.status = WorkerJobStatusEnum.queued
        factory, session = _session_factory_returning_run(run)
        mock_service = AsyncMock(return_value={})

        with (
            patch(
                "app.worker.tasks.admin_task.require_session_factory",
                return_value=factory,
            ),
            patch.dict(
                "app.worker.tasks.admin_task.TASK_REGISTRY",
                {"recompute_all_sites": mock_service},
            ),
        ):
            await run_admin_task(run_id=run_id, task_name="recompute_all_sites")

        mock_service.assert_awaited_once_with(session)
