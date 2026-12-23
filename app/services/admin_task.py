"""Service layer for admin task run persistence.

Provides CRUD helpers for the ``admin_task_run`` table — used by the
controller (create, get, list) and by the worker task (status updates) — and
the :func:`run_recorded_task` helper that runs a system-triggered pass and
records its lifecycle on the table.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import func

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun


async def create_task_run(
    db: AsyncSession,
    task_name: str,
    triggered_by_id: UUID | None = None,
    triggered_by_name: str | None = None,
) -> AdminTaskRun:
    """Create a ``queued`` admin task run row and return it (uncommitted).

    ``triggered_by_name`` is the denormalized user name at trigger time
    (survives user deletion), mirroring the audit_activity ``user_name`` pattern.
    """
    run = AdminTaskRun(
        task_name=task_name,
        status=WorkerJobStatusEnum.queued.value,
        triggered_by_id=triggered_by_id,
        triggered_by_name=triggered_by_name,
    )
    db.add(run)
    await db.flush()
    return run


async def get_task_run(db: AsyncSession, run_id: UUID) -> AdminTaskRun | None:
    """Return a single task run by id, or ``None``."""
    stmt = select(AdminTaskRun).where(AdminTaskRun.id == run_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def latest_succeeded_result(
    db: AsyncSession, task_name: str, *, with_identity: bool = False
) -> dict[str, Any] | None:
    """The result of the latest *succeeded* run of ``task_name``, or ``None``.

    A task whose runs are periodic keeps its watermark here: the result of the
    last run that went through — a failed one says nothing about what was
    loaded, and must not be taken for a state the target holds.

    ``with_identity`` leaves out the runs whose result carries no source
    identity — the counters of a dry run and nothing else. Such a run changed
    nothing, so it is not a watermark: taking it for one would make the next
    run merge the very same sources again.
    """
    stmt = (
        select(AdminTaskRun)
        .where(
            AdminTaskRun.task_name == task_name,
            AdminTaskRun.status == WorkerJobStatusEnum.succeeded.value,
        )
        .order_by(AdminTaskRun.created_at.desc())
        .limit(1)
    )
    if with_identity:
        stmt = stmt.where(
            AdminTaskRun.result.has_key("etag"),
            func.coalesce(AdminTaskRun.result["dry_run"].astext, "false") != "true",
        )
    run = (await db.execute(stmt)).scalars().first()
    return run.result if run is not None else None


async def list_task_runs(
    db: AsyncSession,
    task_name: str | None = None,
    limit: int = 20,
) -> list[AdminTaskRun]:
    """List recent task runs, optionally filtered by task name."""
    stmt = select(AdminTaskRun).order_by(AdminTaskRun.created_at.desc()).limit(limit)
    if task_name is not None:
        stmt = stmt.where(AdminTaskRun.task_name == task_name)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def run_recorded_task(
    db: AsyncSession,
    task_name: str,
    call: Callable[[AsyncSession], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run a system-triggered task body and record it in ``admin_task_run``.

    The row carries no triggering user and is committed as ``running`` before
    the body starts, so a process that dies mid-task leaves an observable run.
    On success the returned result is stored on the row — it is the watermark
    the next run reads (source ETag, BDNB millésime). On failure the session
    is rolled back and the error recorded on a clean transaction before the
    exception is re-raised.
    """
    run = await create_task_run(db, task_name)
    run.status = WorkerJobStatusEnum.running.value
    run.started_at = func.now()
    await db.commit()
    run_id = run.id

    try:
        result = await call(db)
    except Exception as exc:
        await db.rollback()
        failed = await get_task_run(db, run_id)
        if failed is not None:
            failed.status = WorkerJobStatusEnum.failed.value
            failed.error = str(exc)
            failed.finished_at = func.now()
            await db.commit()
        raise

    done = await get_task_run(db, run_id)
    if done is not None:
        done.status = WorkerJobStatusEnum.succeeded.value
        done.result = result
        done.finished_at = func.now()
        await db.commit()
    return result
