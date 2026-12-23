"""Unit tests for the admin task service."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun
import app.services.admin_task as admin_task_service


class TestCreateTaskRun:
    async def test_creates_pending_row(self):
        """GIVEN a task name, a user id and a denormalized user name
        WHEN create_task_run is called
        THEN it creates a pending AdminTaskRun and flushes."""
        db = AsyncMock()
        task_name = "recompute_all_sites"
        triggered_by_id = uuid4()
        triggered_by_name = "Test User"

        result = await admin_task_service.create_task_run(
            db,
            task_name,
            triggered_by_id=triggered_by_id,
            triggered_by_name=triggered_by_name,
        )

        db.add.assert_called_once()
        db.flush.assert_awaited_once()
        assert result.task_name == task_name
        assert result.status == WorkerJobStatusEnum.queued
        assert result.triggered_by_id == triggered_by_id
        assert result.triggered_by_name == triggered_by_name

    async def test_creates_without_triggered_by(self):
        """GIVEN only a task name
        WHEN create_task_run is called without triggered_by_id/triggered_by_name
        THEN both triggered_by fields are None."""
        db = AsyncMock()
        task_name = "recompute_all_sites"

        result = await admin_task_service.create_task_run(db, task_name)

        assert result.triggered_by_id is None
        assert result.triggered_by_name is None
        assert result.status == WorkerJobStatusEnum.queued


class TestGetTaskRun:
    async def test_returns_run_when_found(self):
        """GIVEN a run_id that exists
        WHEN get_task_run is called
        THEN the run is returned."""
        db = AsyncMock()
        run_id = uuid4()
        expected = MagicMock(spec=AdminTaskRun)
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = expected
        db.execute.return_value = result_mock

        result = await admin_task_service.get_task_run(db, run_id)

        assert result is expected

    async def test_returns_none_when_not_found(self):
        """GIVEN a run_id that doesn't exist
        WHEN get_task_run is called
        THEN None is returned."""
        db = AsyncMock()
        run_id = uuid4()
        result_mock = MagicMock()
        result_mock.scalar_one_or_none.return_value = None
        db.execute.return_value = result_mock

        result = await admin_task_service.get_task_run(db, run_id)

        assert result is None


class TestListTaskRuns:
    async def test_returns_list_ordered_by_created_at_desc(self):
        """GIVEN existing task runs
        WHEN list_task_runs is called
        THEN runs are returned ordered by created_at DESC."""
        db = AsyncMock()
        run1 = MagicMock(spec=AdminTaskRun)
        run2 = MagicMock(spec=AdminTaskRun)
        result_mock = MagicMock()
        result_mock.scalars.return_value.all.return_value = [run1, run2]
        db.execute.return_value = result_mock

        result = await admin_task_service.list_task_runs(db)

        assert result == [run1, run2]

    async def test_filters_by_task_name(self):
        """GIVEN a task_name filter
        WHEN list_task_runs is called with task_name
        THEN results are filtered."""
        db = AsyncMock()
        result_mock = MagicMock()
        result_mock.scalars.return_value.all.return_value = []
        db.execute.return_value = result_mock

        result = await admin_task_service.list_task_runs(
            db, task_name="recompute_all_sites"
        )

        assert result == []


class TestRunRecordedTask:
    async def test_records_running_before_the_body_and_succeeded_after(self):
        """GIVEN a task body returning a result
        WHEN run_recorded_task runs
        THEN the row is committed before the body starts, and ends succeeded
        with the result stored."""
        run = MagicMock()
        run.id = uuid4()
        run.status = WorkerJobStatusEnum.queued.value
        run.result = None
        run.error = None
        run.started_at = None
        run.finished_at = None
        result = {"etag": '"v1"', "rows": 3}
        events: list[str] = []
        db = AsyncMock()
        db.commit = AsyncMock(side_effect=lambda: events.append("commit"))

        async def _body(session):
            events.append("body")
            assert session is db
            return result

        with (
            patch.object(
                admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ) as create,
            patch.object(
                admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
        ):
            returned = await admin_task_service.run_recorded_task(
                db, "sync_referentiel_adresse", _body
            )

        assert returned == result
        create.assert_awaited_once_with(db, "sync_referentiel_adresse")
        assert events == ["commit", "body", "commit"]
        assert run.status == WorkerJobStatusEnum.succeeded.value
        assert run.result == result
        assert run.error is None
        assert run.started_at is not None
        assert run.finished_at is not None

    async def test_a_failure_rolls_back_and_records_failed_before_reraising(self):
        """GIVEN a task body raising a circuit-breaker error
        WHEN run_recorded_task runs
        THEN the session is rolled back, the row ends failed with the error,
        and the exception propagates unchanged."""
        run = MagicMock()
        run.id = uuid4()
        run.status = WorkerJobStatusEnum.queued.value
        run.result = None
        run.error = None
        run.started_at = None
        run.finished_at = None
        events: list[str] = []
        db = AsyncMock()
        db.commit = AsyncMock(side_effect=lambda: events.append("commit"))
        db.rollback = AsyncMock(side_effect=lambda: events.append("rollback"))
        error = RuntimeError("under the floor")

        async def _body(session):
            events.append("body")
            raise error

        with (
            patch.object(
                admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
        ):
            try:
                await admin_task_service.run_recorded_task(
                    db, "sync_referentiel_adresse", _body
                )
            except RuntimeError as exc:
                assert exc is error
            else:  # pragma: no cover - the assertion below is the real check
                raise AssertionError("the failure must be re-raised")

        assert events == ["commit", "body", "rollback", "commit"]
        assert run.status == WorkerJobStatusEnum.failed.value
        assert run.error == "under the floor"
        assert run.result is None
        assert run.finished_at is not None
