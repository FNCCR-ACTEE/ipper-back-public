"""Unit tests for the shared Procrastinate job-status read helpers."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

from procrastinate.jobs import Status
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.services.worker_job import (
    _ADMIN_RUNNER_TASK_NAME,
    STALLED_JOB_HEARTBEAT_SECONDS,
    find_blocking_job,
    get_job,
    has_running_job,
    map_job_status,
    reap_stalled_jobs,
)


_APP_PATH = "app.services.worker_job.procrastinate_app"


def _mock_app(jobs: list | None = None, stalled: list | None = None):
    app = AsyncMock()
    app.job_manager.list_jobs_async = AsyncMock(return_value=jobs or [])
    app.job_manager.get_stalled_jobs = AsyncMock(return_value=stalled or [])
    app.job_manager.finish_job_by_id_async = AsyncMock()
    return app


def _job(job_id: int, status: str = "doing", **kwargs) -> SimpleNamespace:
    """Minimal stand-in for a procrastinate Job, with the fields the reaper
    reads (attempts, task_name, task_kwargs)."""
    defaults = {"attempts": 0, "task_name": "some.task", "task_kwargs": {}}
    return SimpleNamespace(id=job_id, status=status, **{**defaults, **kwargs})


def _fake_session_factory(run):
    """Build a (factory, session) pair whose execute() returns ``run``."""
    session = MagicMock(spec=AsyncSession)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    result = MagicMock()
    result.scalar_one_or_none.return_value = run
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    factory = MagicMock(return_value=session)
    return factory, session


class TestMapJobStatus:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("todo", WorkerJobStatusEnum.queued),
            ("doing", WorkerJobStatusEnum.running),
            ("succeeded", WorkerJobStatusEnum.succeeded),
            ("failed", WorkerJobStatusEnum.failed),
            ("cancelled", WorkerJobStatusEnum.cancelled),
            ("aborting", WorkerJobStatusEnum.aborted),
            ("aborted", WorkerJobStatusEnum.aborted),
        ],
    )
    def test_maps_all_procrastinate_statuses(self, raw, expected):
        assert map_job_status(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "surprise"])
    def test_unknown_status_falls_back_to_failed(self, raw):
        assert map_job_status(raw) == WorkerJobStatusEnum.failed


class TestGetJob:
    @pytest.mark.asyncio
    async def test_returns_first_job(self):
        job = SimpleNamespace(id=42, status="todo")
        app = _mock_app(jobs=[job])
        with patch(_APP_PATH, app):
            assert await get_job(42) is job
        app.job_manager.list_jobs_async.assert_awaited_once_with(id=42)

    @pytest.mark.asyncio
    async def test_returns_none_when_unknown(self):
        with patch(_APP_PATH, _mock_app()):
            assert await get_job(42) is None


class TestHasRunningJob:
    @pytest.mark.asyncio
    async def test_true_when_a_live_doing_job_holds_the_lock(self):
        """GIVEN a job in ``doing`` whose worker is alive
        WHEN has_running_job is called
        THEN it returns True."""
        doing = _job(1)
        app = _mock_app(jobs=[doing])
        with patch(_APP_PATH, app):
            assert await has_running_job("some-lock") is True
        app.job_manager.list_jobs_async.assert_awaited_once_with(
            queueing_lock="some-lock", status="doing"
        )
        app.job_manager.get_stalled_jobs.assert_awaited_once_with(
            seconds_since_heartbeat=STALLED_JOB_HEARTBEAT_SECONDS
        )

    @pytest.mark.asyncio
    async def test_false_when_the_doing_job_is_stalled(self):
        """GIVEN a ``doing`` job whose worker died mid-run (stalled)
        WHEN has_running_job is called
        THEN it returns False: the job executes nothing and must not block."""
        stalled = _job(1)
        app = _mock_app(jobs=[stalled], stalled=[stalled])
        with patch(_APP_PATH, app):
            assert await has_running_job("some-lock") is False

    @pytest.mark.asyncio
    async def test_false_when_no_running_job(self):
        """GIVEN no job in ``doing``
        WHEN has_running_job is called
        THEN the stall detection is not even queried."""
        with patch(_APP_PATH, _mock_app()):
            assert await has_running_job("some-lock") is False


class TestFindBlockingJob:
    @pytest.mark.asyncio
    async def test_returns_doing_job_first(self):
        """GIVEN both a running and a queued job hold the lock
        WHEN find_blocking_job is called
        THEN the running job wins (the queueing-lock index only guards todo)."""
        doing = _job(7)
        app = _mock_app()
        app.job_manager.list_jobs_async = AsyncMock(
            side_effect=[[doing], [SimpleNamespace(id=3, status="todo")]]
        )
        with patch(_APP_PATH, app):
            assert await find_blocking_job("some-lock") is doing
        # Short-circuits: the live running job wins without a todo read.
        assert app.job_manager.list_jobs_async.await_args_list == [
            call(queueing_lock="some-lock", status="doing"),
        ]

    @pytest.mark.asyncio
    async def test_ignores_stalled_doing_job_and_reports_todo(self):
        """GIVEN a ``doing`` job orphaned by a worker crash and a queued job
        WHEN find_blocking_job is called
        THEN the stalled job is skipped (it can never finish) and the queued
        job is reported instead."""
        stalled = _job(7)
        todo = SimpleNamespace(id=3, status="todo")
        app = _mock_app(stalled=[stalled])
        app.job_manager.list_jobs_async = AsyncMock(side_effect=[[stalled], [todo]])
        with patch(_APP_PATH, app):
            assert await find_blocking_job("some-lock") is todo

    @pytest.mark.asyncio
    async def test_returns_none_when_only_a_stalled_doing_job_holds_the_lock(self):
        """GIVEN the lock is only referenced by a ``doing`` job whose worker
        died mid-run
        WHEN find_blocking_job is called
        THEN it returns None: the lock is effectively free."""
        stalled = _job(7)
        app = _mock_app(stalled=[stalled])
        app.job_manager.list_jobs_async = AsyncMock(side_effect=[[stalled], []])
        with patch(_APP_PATH, app):
            assert await find_blocking_job("some-lock") is None

    @pytest.mark.asyncio
    async def test_returns_todo_job_when_nothing_is_doing(self):
        todo = SimpleNamespace(id=3, status="todo")
        app = _mock_app()
        app.job_manager.list_jobs_async = AsyncMock(side_effect=[[], [todo]])
        with patch(_APP_PATH, app):
            assert await find_blocking_job("some-lock") is todo

    @pytest.mark.asyncio
    async def test_returns_none_when_lock_is_free(self):
        """GIVEN no doing and no todo job
        WHEN find_blocking_job is called
        THEN it returns None and never queries the stalled jobs."""
        app = _mock_app()
        app.job_manager.list_jobs_async = AsyncMock(side_effect=[[], []])
        with patch(_APP_PATH, app):
            assert await find_blocking_job("some-lock") is None
        app.job_manager.get_stalled_jobs.assert_not_awaited()


class TestReapStalledJobs:
    @pytest.mark.asyncio
    async def test_marks_stalled_jobs_failed(self):
        """GIVEN two jobs stuck in ``doing`` on dead workers
        WHEN reap_stalled_jobs is called
        THEN both are transitioned to ``failed`` (kept, not deleted) and
        their ids are returned."""
        job_a, job_b = _job(11, attempts=3), _job(12, attempts=1)
        app = _mock_app(stalled=[job_a, job_b])
        with patch(_APP_PATH, app):
            assert await reap_stalled_jobs() == [11, 12]
        assert app.job_manager.finish_job_by_id_async.await_args_list == [
            call(job_id=11, status=Status.FAILED, delete_job=False),
            call(job_id=12, status=Status.FAILED, delete_job=False),
        ]

    @pytest.mark.asyncio
    async def test_keeps_sweeping_when_one_job_cannot_be_reaped(self):
        """GIVEN a stalled job already finished by a concurrent reaper
        WHEN reap_stalled_jobs is called
        THEN the failure is logged and the remaining stalled jobs are reaped."""
        racing, healthy = _job(11), _job(12)
        app = _mock_app(stalled=[racing, healthy])
        app.job_manager.finish_job_by_id_async = AsyncMock(
            side_effect=[RuntimeError("not in doing"), None]
        )
        with patch(_APP_PATH, app):
            assert await reap_stalled_jobs() == [12]

    @pytest.mark.asyncio
    async def test_finalizes_the_admin_task_run_row(self):
        """GIVEN a stalled job of the generic admin runner with a non
        terminal ``admin_task_run`` row
        WHEN reap_stalled_jobs is called
        THEN the row is finalized as failed with an explicit error."""
        run = SimpleNamespace(status=WorkerJobStatusEnum.running.value)
        factory, session = _fake_session_factory(run)
        job = _job(
            11,
            task_name=_ADMIN_RUNNER_TASK_NAME,
            task_kwargs={"run_id": "2b6a2c7e-0000-0000-0000-000000000001"},
        )
        app = _mock_app(stalled=[job])
        with patch(_APP_PATH, app):
            assert await reap_stalled_jobs(session_factory=factory) == [11]
        session.commit.assert_awaited_once()
        assert run.status == WorkerJobStatusEnum.failed.value
        assert run.error
        assert run.finished_at is not None

    @pytest.mark.asyncio
    async def test_leaves_terminal_admin_task_run_rows_alone(self):
        """GIVEN a stalled admin runner job whose run row already succeeded
        WHEN reap_stalled_jobs is called
        THEN the row is left untouched."""
        run = SimpleNamespace(status=WorkerJobStatusEnum.succeeded.value)
        factory, session = _fake_session_factory(run)
        job = _job(
            11,
            task_name=_ADMIN_RUNNER_TASK_NAME,
            task_kwargs={"run_id": "2b6a2c7e-0000-0000-0000-000000000001"},
        )
        app = _mock_app(stalled=[job])
        with patch(_APP_PATH, app):
            assert await reap_stalled_jobs(session_factory=factory) == [11]
        session.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ignores_jobs_without_admin_task_run_row(self):
        """GIVEN a stalled job that is not the generic admin runner
        WHEN reap_stalled_jobs is called
        THEN no session is opened (the periodic cron jobs have no run row)."""
        job = _job(11, task_name="app.worker.tasks.adresse_sync.sync_adresses_periodic")
        app = _mock_app(stalled=[job])
        with patch(_APP_PATH, app):
            assert await reap_stalled_jobs(session_factory=MagicMock()) == [11]

    @pytest.mark.asyncio
    async def test_uses_the_worker_session_factory_by_default(self):
        """GIVEN a stalled admin runner job and no explicit session factory
        WHEN reap_stalled_jobs is called
        THEN it falls back to the shared worker session factory."""
        run = SimpleNamespace(status=WorkerJobStatusEnum.running.value)
        factory, _session = _fake_session_factory(run)
        job = _job(
            11,
            task_name=_ADMIN_RUNNER_TASK_NAME,
            task_kwargs={"run_id": "2b6a2c7e-0000-0000-0000-000000000001"},
        )
        app = _mock_app(stalled=[job])
        with (
            patch(_APP_PATH, app),
            patch(
                "app.services.worker_job.require_session_factory",
                return_value=factory,
            ) as require_session_factory,
        ):
            await reap_stalled_jobs()
        require_session_factory.assert_called_once_with()


class TestAdminRunnerTaskName:
    def test_pinned_task_name_matches_the_task(self):
        """GIVEN the literal admin runner task name constant
        WHEN compared with the registered task
        THEN they match (renaming the task must update the constant)."""
        from app.worker.tasks.admin_task import run_admin_task

        assert _ADMIN_RUNNER_TASK_NAME == run_admin_task.name
