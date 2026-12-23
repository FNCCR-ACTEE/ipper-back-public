"""Integration tests for the stalled-job reaper (worker startup sweep).

The Procrastinate queue is replaced by the shared in-memory connector
(``procrastinate_in_memory`` fixture), which implements the same
heartbeat-based stall detection as the real connector: a ``doing`` job is
stalled when its worker row is pruned (``worker_id`` NULL) or stale.

The reaper and the tests share engine-bound sessions (``reaper_session_factory``):
``integration_db_session`` runs inside an outer transaction whose writes are
invisible to other connections.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.sql import func

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun
from app.services import worker_job as worker_job_service
from app.worker.tasks.admin_task import run_admin_task


@pytest.fixture
def reaper_session_factory(integration_engine: AsyncEngine) -> async_sessionmaker:
    """Real session factory the reaper uses to finalize admin task run rows."""
    return async_sessionmaker(
        bind=integration_engine, expire_on_commit=False, class_=AsyncSession
    )


async def _defer_admin_runner_job(procrastinate_in_memory, run_id: str) -> int:
    """Defer the generic admin runner the way the admin endpoints do."""
    return await run_admin_task.configure(
        queueing_lock=f"reap-{run_id}", lock=f"reap-{run_id}"
    ).defer_async(run_id=run_id, task_name="sync_adresses")


def _mark_stalled(procrastinate_in_memory, job_id: int) -> None:
    """Simulate a worker crash mid-execution: the job was fetched (doing)
    then its worker row was pruned at restart (worker_id NULL)."""
    job = procrastinate_in_memory.jobs[job_id]
    job["status"] = "doing"
    job["worker_id"] = None


@pytest.fixture
async def admin_run_row(reaper_session_factory):
    """Factory creating an ``admin_task_run`` row with the given status.

    Rows are deleted after the test: the integration database is shared by
    the whole test session and other tests count its rows."""
    created: list = []

    async def make(status: WorkerJobStatusEnum) -> AdminTaskRun:
        async with reaper_session_factory() as session:
            run = AdminTaskRun(task_name="sync_adresses", status=status.value)
            if status == WorkerJobStatusEnum.running:
                run.started_at = func.now()
            session.add(run)
            await session.commit()
            created.append(run.id)
            return run

    yield make

    async with reaper_session_factory() as session:
        for run_id in created:
            row = await session.get(AdminTaskRun, run_id)
            if row is not None:
                await session.delete(row)
        await session.commit()


@pytest.mark.asyncio
async def test_reap_marks_stalled_doing_job_failed(
    procrastinate_in_memory,
    reaper_session_factory,
):
    """GIVEN a job fetched by a worker that died mid-execution (doing, no
    worker row left)
    WHEN the startup reaping runs
    THEN the job is transitioned to failed and reported as reaped."""
    job_id = await _defer_admin_runner_job(procrastinate_in_memory, str(uuid4()))
    _mark_stalled(procrastinate_in_memory, job_id)

    reaped = await worker_job_service.reap_stalled_jobs(
        session_factory=reaper_session_factory
    )

    assert reaped == [job_id]
    assert procrastinate_in_memory.jobs[job_id]["status"] == "failed"


@pytest.mark.asyncio
async def test_reap_leaves_live_and_queued_jobs_alone(
    procrastinate_in_memory,
    reaper_session_factory,
):
    """GIVEN a job executing on a live worker (fresh heartbeat) and a job
    still queued
    WHEN the startup reaping runs
    THEN neither is touched and nothing is reported as reaped."""
    live_job_id = await _defer_admin_runner_job(procrastinate_in_memory, str(uuid4()))
    live_job = procrastinate_in_memory.jobs[live_job_id]
    live_job["status"] = "doing"
    procrastinate_in_memory.workers[1] = datetime.now(UTC)
    live_job["worker_id"] = 1

    todo_job_id = await _defer_admin_runner_job(procrastinate_in_memory, str(uuid4()))

    reaped = await worker_job_service.reap_stalled_jobs(
        session_factory=reaper_session_factory
    )

    assert reaped == []
    assert procrastinate_in_memory.jobs[live_job_id]["status"] == "doing"
    assert procrastinate_in_memory.jobs[todo_job_id]["status"] == "todo"


@pytest.mark.asyncio
async def test_reap_finalizes_running_admin_task_run_row(
    procrastinate_in_memory,
    reaper_session_factory,
    admin_run_row,
):
    """GIVEN a stalled admin runner job whose ``admin_task_run`` row is
    still ``running``
    WHEN the startup reaping runs
    THEN the row is finalized as failed with an error and a finished_at."""
    run = await admin_run_row(WorkerJobStatusEnum.running)
    job_id = await _defer_admin_runner_job(procrastinate_in_memory, str(run.id))
    _mark_stalled(procrastinate_in_memory, job_id)

    reaped = await worker_job_service.reap_stalled_jobs(
        session_factory=reaper_session_factory
    )
    assert reaped == [job_id]

    async with reaper_session_factory() as session:
        refreshed = await session.get(AdminTaskRun, run.id)
        assert refreshed.status == WorkerJobStatusEnum.failed.value
        assert refreshed.error
        assert refreshed.finished_at is not None


@pytest.mark.asyncio
async def test_reap_leaves_terminal_admin_task_run_row_alone(
    procrastinate_in_memory,
    reaper_session_factory,
    admin_run_row,
):
    """GIVEN a stalled admin runner job whose run row already succeeded
    WHEN the startup reaping runs
    THEN the row is left untouched."""
    run = await admin_run_row(WorkerJobStatusEnum.succeeded)
    job_id = await _defer_admin_runner_job(procrastinate_in_memory, str(run.id))
    _mark_stalled(procrastinate_in_memory, job_id)

    reaped = await worker_job_service.reap_stalled_jobs(
        session_factory=reaper_session_factory
    )
    assert reaped == [job_id]

    async with reaper_session_factory() as session:
        refreshed = await session.get(AdminTaskRun, run.id)
        assert refreshed.status == WorkerJobStatusEnum.succeeded.value
        assert refreshed.error is None
        assert refreshed.finished_at is None
