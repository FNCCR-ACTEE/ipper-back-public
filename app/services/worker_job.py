"""Shared read access to Procrastinate job status.

Single place mapping Procrastinate's internal job statuses to the API wire
vocabulary (``WorkerJobStatusEnum``), wrapping the ``job_manager`` reads used
by the endpoints that expose or deduplicate background jobs (Enedis
consumption fetch, admin task runs), and reaping jobs orphaned by a worker
crash (see ``reap_stalled_jobs``).
"""

from collections.abc import Callable, Iterable
import logging
from uuid import UUID

from procrastinate import jobs as procrastinate_jobs
from procrastinate.jobs import Job
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

#: A ``doing`` job whose worker has not heartbeated for this long is stalled
#: (its worker died mid-run). Matches procrastinate's own default pairing of
#: ``update_heartbeat_interval`` / ``stalled_worker_timeout`` on the worker:
#: a live worker heartbeats well below this threshold, a dead one never does.
STALLED_JOB_HEARTBEAT_SECONDS = 30

#: Fully qualified name of the generic admin runner task. Its jobs carry a
#: ``run_id`` argument pointing at the ``admin_task_run`` row to finalize.
#: Kept as a literal (instead of importing the task) to avoid pulling the
#: whole services layer into every API process; pinned by a unit test.
_ADMIN_RUNNER_TASK_NAME = "app.worker.tasks.admin_task.run_admin_task"

#: Error message stored on ``admin_task_run`` rows finalized by the reaper.
_REAPED_RUN_ERROR = "Procrastinate job reaped: its worker died mid-execution"


# Procrastinate job status → API status. "aborting" is legacy in
# Procrastinate 3.x but still a possible row value.
_STATUS_MAP: dict[str, WorkerJobStatusEnum] = {
    "todo": WorkerJobStatusEnum.queued,
    "doing": WorkerJobStatusEnum.running,
    "succeeded": WorkerJobStatusEnum.succeeded,
    "failed": WorkerJobStatusEnum.failed,
    "cancelled": WorkerJobStatusEnum.cancelled,
    "aborting": WorkerJobStatusEnum.aborted,
    "aborted": WorkerJobStatusEnum.aborted,
}


def map_job_status(status: str | None) -> WorkerJobStatusEnum:
    """Map a raw Procrastinate status to the API vocabulary (unknown → failed)."""
    return _STATUS_MAP.get(status or "", WorkerJobStatusEnum.failed)


async def get_job(job_id: int) -> Job | None:
    """Return the Procrastinate job with this id, or None if unknown."""
    jobs = list(await procrastinate_app.job_manager.list_jobs_async(id=job_id))
    return jobs[0] if jobs else None


async def _filter_live_jobs(jobs: Iterable[Job]) -> list[Job]:
    """Drop the stalled jobs from a list of ``doing`` jobs.

    A stalled job is a ``doing`` job whose worker is gone: procrastinate
    pruned the dead worker row (the job's ``worker_id`` became NULL) or the
    worker stopped heartbeating. Such a job can never finish and holds no
    resource anymore — treating it as running would block the locks it
    references forever (see ``reap_stalled_jobs`` for the cleanup).
    """
    jobs = list(jobs)
    if not jobs:
        return jobs
    stalled_ids = {
        job.id
        for job in await procrastinate_app.job_manager.get_stalled_jobs(
            seconds_since_heartbeat=STALLED_JOB_HEARTBEAT_SECONDS
        )
    }
    return [job for job in jobs if job.id not in stalled_ids]


async def has_running_job(queueing_lock: str) -> bool:
    """True if a job with this queueing lock is executing on a live worker.

    Complements the queueing lock itself, whose unique index only covers
    jobs waiting in the queue (``status='todo'``) — not running ones.
    Stalled ``doing`` jobs (worker died mid-run) are ignored: they execute
    nothing and must not block a new run.
    """
    running = await procrastinate_app.job_manager.list_jobs_async(
        queueing_lock=queueing_lock, status="doing"
    )
    return bool(await _filter_live_jobs(running))


async def find_blocking_job(queueing_lock: str) -> Job | None:
    """Return the procrastinate job currently holding this queueing lock.

    A queueing lock is held by jobs waiting in the queue (``todo`` — the only
    state covered by the ``procrastinate_jobs_queueing_lock_idx`` partial
    unique index) and by jobs currently executing on a live worker (``doing``
    with a fresh heartbeat — invisible to the index, hence this explicit
    read). ``doing`` jobs whose worker is gone (stalled) hold nothing and are
    skipped, so a worker crash cannot block the lock forever.

    Live and queued jobs can coexist (the index does not prevent a new
    ``todo`` job while a ``doing`` one runs), in which case the running job
    is reported first. Returns ``None`` when the lock is free.
    """
    doing = await _filter_live_jobs(
        await procrastinate_app.job_manager.list_jobs_async(
            queueing_lock=queueing_lock, status="doing"
        )
    )
    if doing:
        return doing[0]
    todo = await procrastinate_app.job_manager.list_jobs_async(
        queueing_lock=queueing_lock, status="todo"
    )
    return next(iter(todo), None)


async def reap_stalled_jobs(
    *,
    seconds_since_heartbeat: float = STALLED_JOB_HEARTBEAT_SECONDS,
    session_factory: Callable[[], AsyncSession] | None = None,
) -> list[int]:
    """Mark as ``failed`` every job stuck in ``doing`` on a dead worker.

    When a worker dies abruptly (SIGKILL, OOM kill, host reboot) mid-job,
    procrastinate leaves the job in ``doing`` forever: nobody will ever
    finish it, yet it keeps its ``lock``/``queueing_lock`` and blocks every
    later deferral sharing them (e.g. a crashed weekly ``adresse-sync`` cron
    job blocking ``POST /admin/adresses/sync`` for good). Procrastinate
    detects such jobs via worker heartbeats (``get_stalled_jobs``: worker row
    pruned, ``worker_id`` NULL, or stale heartbeat) but never recovers them.

    Called by the worker entrypoint at startup, before any job is fetched, so
    it can never reap a job of the current worker; jobs of other, live
    workers (scaled deployments) have fresh heartbeats and are equally safe.
    A job reaped here is marked ``failed`` — not retried: its attempts are
    usually exhausted, and the cron schedules that produce these jobs rerun
    them anyway.

    Returns the ids of the reaped jobs.
    """
    stalled_jobs = await procrastinate_app.job_manager.get_stalled_jobs(
        seconds_since_heartbeat=seconds_since_heartbeat
    )
    reaped: list[int] = []
    for job in stalled_jobs:
        try:
            await procrastinate_app.job_manager.finish_job_by_id_async(
                job_id=job.id,
                status=procrastinate_jobs.Status.FAILED,
                delete_job=False,
            )
        except Exception:
            # A concurrent reaper (scaled workers starting together) may have
            # finished this job first: leave it alone, sweep the rest.
            logger.warning(
                "Stalled job %s could not be reaped (already finished?)",
                job.id,
                exc_info=True,
            )
            continue
        logger.warning(
            "Reaped stalled job %s (task=%s, attempts=%s): its worker died "
            "mid-execution, marked as failed to release its locks",
            job.id,
            job.task_name,
            job.attempts,
        )
        reaped.append(job.id)
        await _fail_admin_task_run_row(job, session_factory=session_factory)
    return reaped


async def _fail_admin_task_run_row(
    job: Job,
    *,
    session_factory: Callable[[], AsyncSession] | None,
) -> None:
    """Mirror a reaped ``run_admin_task`` job on its ``admin_task_run`` row.

    The generic runner records the failure itself on success paths, but its
    worker died: without this, the row would stay ``running`` forever. Rows
    already terminal (or missing) are left untouched. No-op for any other
    task: only the generic runner carries the ``run_id`` of a row, the
    periodic address syncs record theirs from inside the job.
    """
    if job.task_name != _ADMIN_RUNNER_TASK_NAME:
        return
    run_id = (job.task_kwargs or {}).get("run_id")
    if not run_id:
        return
    if session_factory is None:
        session_factory = require_session_factory()
    async with session_factory() as session:
        run = (
            await session.execute(
                select(AdminTaskRun).where(AdminTaskRun.id == UUID(str(run_id)))
            )
        ).scalar_one_or_none()
        if run is None or run.status in (
            WorkerJobStatusEnum.succeeded.value,
            WorkerJobStatusEnum.failed.value,
        ):
            return
        run.status = WorkerJobStatusEnum.failed.value
        run.error = _REAPED_RUN_ERROR
        run.finished_at = func.now()
        await session.commit()
        logger.warning(
            "Admin task run %s finalized as failed (its procrastinate job "
            "%s was reaped after a worker crash)",
            run_id,
            job.id,
        )
