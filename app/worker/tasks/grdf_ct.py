"""GRDF ADICT technical and contractual data tasks.

``grdf_sync_ct_pdl`` stores the technical and contractual data of one gas
PDL (right activation, monthly fan-out); ``grdf_sync_ct_monthly`` (periodic)
defers it for every PDL holding an ``Active`` access right. Business logic
lives in ``app.services.pdl_grdf``.

Retry policy (``app.worker.retry.grdf_retry_strategy``): only transient ADICT
failures are retried. Every task is a no-op when
``GRDF_ADICT_SYNC_ENABLED`` is false.

Service modules are imported lazily inside the tasks: the services defer to
this module, a module-level import would be a cycle on the worker's cold
import.
"""

import logging
import uuid

from app.core.settings import get_grdf_adict_settings
from app.worker.app import procrastinate_app
from app.worker.retry import grdf_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

# Same queue as the access rights tasks (kept as a literal: importing
# ``tasks.grdf_droit_acces`` here would couple the two task modules).
GRDF_QUEUE = "grdf"
GRDF_SYNC_CT_LOCK = "grdf-sync-ct"
SKIPPED_SYNC_DISABLED = {"status": "skipped_sync_disabled"}


def _sync_disabled(label: str) -> bool:
    if get_grdf_adict_settings().sync_enabled:
        return False
    logger.info("GRDF %s skipped: sync disabled", label)
    return True


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_sync_ct_pdl(*, pdl_id: str) -> dict:
    """Store GRDF's technical and contractual data on one gas PDL."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectin_polymorphic

    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.models.pdl import PDL, PDLGazNaturel
    from app.services import pdl_grdf as service

    if _sync_disabled(f"technical and contractual data sync of PDL {pdl_id}"):
        return SKIPPED_SYNC_DISABLED
    async with require_session_factory()() as session:
        pdl = (
            await session.execute(
                select(PDL)
                .options(selectin_polymorphic(PDL, [PDLGazNaturel]))
                .where(PDL.id == uuid.UUID(pdl_id))
            )
        ).scalar_one_or_none()
        if not isinstance(pdl, PDLGazNaturel):
            logger.info(
                "GRDF technical and contractual data sync skipped: PDL %s is "
                "missing or not natural gas",
                pdl_id,
            )
            return {"pdl_id": pdl_id, "status": "skipped_not_gaz_naturel"}
        async with get_grdf_adict_client() as client:
            result = await service.sync_donnees_contractuelles_techniques(
                session, client, pdl
            )
    logger.info("GRDF technical and contractual data of PDL %s: %s", pdl_id, result)
    return {"pdl_id": pdl_id, **result}


@procrastinate_app.periodic(
    cron=get_grdf_adict_settings().ct_cron,
    queueing_lock=GRDF_SYNC_CT_LOCK,
)
@procrastinate_app.task(
    queue=GRDF_QUEUE,
    retry=grdf_retry_strategy(),
    lock=GRDF_SYNC_CT_LOCK,
)
async def grdf_sync_ct_monthly(*, timestamp: int) -> dict:
    """Monthly sweep: defer the sync of every PDL with an ``Active`` right."""
    from app.services import pdl_grdf as service

    if _sync_disabled("technical and contractual data sweep"):
        return SKIPPED_SYNC_DISABLED
    async with require_session_factory()() as session:
        result = await service.sync_ct_all(session)
    logger.info("GRDF technical and contractual data sweep finished: %s", result)
    return result
