"""Generic admin task runner.

Provides a single ``run_admin_task`` Procrastinate task that dispatches to
the appropriate service function based on ``task_name``.  Each call manages
the lifecycle of the corresponding ``admin_task_run`` row.

Adding a new background admin task requires only:
1. An entry in ``TASK_REGISTRY`` mapping ``task_name → callable(session)``
2. An endpoint that creates an ``admin_task_run`` row + defers this task
"""

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.sql import func

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun
from app.services import (
    adoption_email as adoption_email_service,
    adresse as adresse_service,
    bdnb_adresse as bdnb_adresse_service,
    enedis_sync as enedis_sync_service,
    grdf_preuve as grdf_preuve_service,
    grdf_sync as grdf_sync_service,
    referentiel_adresse_sync as referentiel_adresse_sync_service,
    site as site_service,
)
from app.services.data_diff import external as data_diff_external_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

ADMIN_QUEUE = "admin"

#: Registry of task_name → async callable(session).
#: Each callable must accept an async session and return a dict.
TASK_REGISTRY: dict[str, callable] = {
    "recompute_all_sites": site_service.recompute_all_sites_computed_fields,
    "backfill_enedis_consents": enedis_sync_service.backfill_all_consented_ops,
    "verify_enedis_pdls": enedis_sync_service.verify_all_electricity_pdls,
    "sync_grdf_droits": grdf_sync_service.sync_droits_admin,
    "backfill_grdf_consents": grdf_sync_service.backfill_all_grdf_ops,
    "transmettre_grdf_preuve": grdf_preuve_service.transmettre_preuve_admin,
    "sync_adresses": adresse_service.sync_adresses,
    "drain_external_diffs": data_diff_external_service.drain_external_diffs,
    "send_adoption_emails": adoption_email_service.run_adoption_emails,
    "sync_referentiel_adresse": (
        referentiel_adresse_sync_service.sync_referentiel_adresse
    ),
    "sync_referentiel_adresse_bdnb": bdnb_adresse_service.sync_bdnb_adresse,
}


async def _get_run(session, run_id: str) -> AdminTaskRun:
    stmt = select(AdminTaskRun).where(AdminTaskRun.id == UUID(run_id))
    run = (await session.execute(stmt)).scalar_one_or_none()
    if run is None:
        raise ValueError(f"AdminTaskRun not found: {run_id}")
    return run


@procrastinate_app.task(queue=ADMIN_QUEUE)
async def run_admin_task(
    *, run_id: str, task_name: str, params: dict | None = None
) -> dict:
    """Execute a named admin task and update its ``admin_task_run`` row.

    ``params`` are forwarded to the service callable as keyword arguments
    (e.g. ``{"force": True}`` for ``verify_enedis_pdls``); omitted or empty,
    the callable is invoked with the session only.

    Lifecycle:
    1. Load the ``admin_task_run`` row by ``run_id``
    2. Set ``status='running'``, ``started_at=now()`` — committed immediately
       so pollers actually observe the running state
    3. Dispatch to the registered service callable
    4. On success: set ``status='succeeded'``, store result, ``finished_at=now()``
    5. On failure: rollback the (possibly aborted) transaction first, then
       record ``status='failed'`` + error on a clean transaction, re-raise
    """
    if task_name not in TASK_REGISTRY:
        raise ValueError(f"Unknown admin task: {task_name}")

    session_factory = require_session_factory()

    async with session_factory() as session:
        run = await _get_run(session, run_id)

        run.status = WorkerJobStatusEnum.running
        run.started_at = func.now()
        await session.commit()

        try:
            task_func = TASK_REGISTRY[task_name]
            task_result = await task_func(session, **(params or {}))

            run.status = WorkerJobStatusEnum.succeeded
            run.result = task_result
            run.finished_at = func.now()
            await session.commit()

            logger.info("Admin task '%s' succeeded (run_id=%s)", task_name, run_id)
            return {"run_id": run_id, "status": "succeeded"}
        except Exception as exc:
            # The callable may have aborted the transaction: roll back before
            # writing the failure, and re-load the row (expired by rollback).
            await session.rollback()
            run = await _get_run(session, run_id)
            run.status = WorkerJobStatusEnum.failed
            run.error = str(exc)
            run.finished_at = func.now()
            await session.commit()

            logger.exception("Admin task '%s' failed (run_id=%s)", task_name, run_id)
            raise
