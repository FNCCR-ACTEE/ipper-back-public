"""GRDF ADICT consumption collection tasks.

- ``grdf_backfill_pdl``: full history of one PDL, deferred when its access
  right turns ``Active`` and by the backfill sweep;
- ``grdf_sync_pdl``: one PDL over a window (regular syncs);
- ``grdf_sync_op``: fan-out over the PDLs of an OP;
- ``grdf_sync_publiees_monthly`` (periodic): published data of the 6M
  meters;
- ``grdf_sync_informatives_daily`` (periodic): published and informative
  data, together, of the 1M and MM meters (and of those whose frequency is
  not known yet), published data of the JJ meters.

The jobs of one PDL share the execution lock of its on-demand fetch (set at
defer time by the service): they never run concurrently.

Business logic lives in ``app.services.grdf_sync``.

Retry policy (``app.worker.retry.grdf_retry_strategy``): only transient ADICT
failures are retried; definitive refusals are absorbed by the service and
recorded in ``pdl_sync_state``. Every task is a no-op when
``GRDF_ADICT_SYNC_ENABLED`` is false.

Service modules are imported lazily inside the tasks: the services defer to
this module, a module-level import would be a cycle on the worker's cold
import.
"""

from datetime import date
import logging
import uuid

from app.core.settings import get_grdf_adict_settings
from app.worker.app import procrastinate_app
from app.worker.retry import grdf_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

# Same queue as the other GRDF tasks (kept as a literal: importing another
# task module here would couple the task modules).
GRDF_QUEUE = "grdf"
GRDF_SYNC_PUBLIEES_LOCK = "grdf-sync-publiees"
GRDF_SYNC_INFORMATIVES_LOCK = "grdf-sync-informatives"
SKIPPED_SYNC_DISABLED = {"status": "skipped_sync_disabled"}


def _sync_disabled(label: str) -> bool:
    if get_grdf_adict_settings().sync_enabled:
        return False
    logger.info("GRDF %s skipped: sync disabled", label)
    return True


async def _sync_pdl(
    pdl_id: str,
    date_debut: str | None,
    date_fin: str | None,
    *,
    backfill: bool,
) -> dict:
    """Load the gas PDL and run its consumption sync.

    The subclass columns (``frequence_releve`` lives on ``pdl_gaznaturel``)
    are loaded eagerly: an implicit lazy load under an ``AsyncSession``
    raises ``MissingGreenlet``.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import selectin_polymorphic

    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.models.pdl import PDL, PDLGazNaturel
    from app.services import grdf_sync as service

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
                "GRDF consumption sync skipped: PDL %s is missing or not natural gas",
                pdl_id,
            )
            return {"pdl_id": pdl_id, "status": "skipped_not_gaz_naturel"}
        async with get_grdf_adict_client() as client:
            result = await service.sync_pdl_readings(
                session,
                client,
                pdl,
                date.fromisoformat(date_debut) if date_debut else None,
                date.fromisoformat(date_fin) if date_fin else None,
                backfill=backfill,
            )
    logger.info("GRDF consumption sync of PDL %s: %s", pdl_id, result)
    return {"pdl_id": pdl_id, **result}


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_backfill_pdl(*, pdl_id: str) -> dict:
    """Collect the full consumption history of one gas PDL."""
    if _sync_disabled(f"consumption backfill of PDL {pdl_id}"):
        return SKIPPED_SYNC_DISABLED
    return await _sync_pdl(pdl_id, None, None, backfill=True)


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_sync_pdl(
    *,
    pdl_id: str,
    date_debut: str | None = None,
    date_fin: str | None = None,
    backfill: bool = False,
) -> dict:
    """Collect the consumptions of one gas PDL over ``[date_debut, date_fin)``
    (ISO dates; the full history when omitted), every data family the meter
    is served for."""
    if _sync_disabled(f"consumption sync of PDL {pdl_id}"):
        return SKIPPED_SYNC_DISABLED
    return await _sync_pdl(pdl_id, date_debut, date_fin, backfill=backfill)


@procrastinate_app.task(queue=GRDF_QUEUE)
async def grdf_sync_op(
    *,
    op_id: str,
    date_debut: str | None = None,
    date_fin: str | None = None,
    backfill: bool = False,
) -> dict:
    """Fan a consumption collection out to the gas PDLs of an OP.

    No-ops if the OP no longer holds an active GRDF consent at execution
    time. ``backfill`` defers the full history of the PDLs not backfilled
    yet; otherwise every PDL is synced over its sliding window
    (``date_debut``/``date_fin`` are kept for symmetry with the Enedis task
    and ignored: the window depends on each meter's reading frequency).
    """
    from app.services import (
        grdf_droit_acces as grdf_droit_acces_service,
        grdf_sync as service,
    )

    if _sync_disabled(f"consumption sync of OP {op_id}"):
        return {"op_id": op_id, **SKIPPED_SYNC_DISABLED}
    async with require_session_factory()() as session:
        consent = await grdf_droit_acces_service.get_active_grdf_consentement(
            session, op_id
        )
        if consent is None:
            logger.info("GRDF sync skipped for OP %s: no active consent", op_id)
            return {"op_id": op_id, "status": "skipped_no_consent"}
        if backfill:
            result = await service.backfill_pdls(session, op_id)
        else:
            result = await service.sync_op(session, op_id)
    logger.info("GRDF consumption sync fanned out for OP %s: %s", op_id, result)
    return {"op_id": op_id, **result, "status": "fanned_out"}


@procrastinate_app.periodic(
    cron=get_grdf_adict_settings().publiees_cron,
    queueing_lock=GRDF_SYNC_PUBLIEES_LOCK,
)
@procrastinate_app.task(queue=GRDF_QUEUE, lock=GRDF_SYNC_PUBLIEES_LOCK)
async def grdf_sync_publiees_monthly(*, timestamp: int) -> dict:
    """Monthly sweep of the published consumptions of the 6M meters."""
    from app.services import grdf_sync as service

    if _sync_disabled("published consumptions sweep"):
        return SKIPPED_SYNC_DISABLED
    async with require_session_factory()() as session:
        result = await service.sync_publiees_monthly(session)
    logger.info("GRDF published consumptions sweep finished: %s", result)
    return result


@procrastinate_app.periodic(
    cron=get_grdf_adict_settings().informatives_cron,
    queueing_lock=GRDF_SYNC_INFORMATIVES_LOCK,
)
@procrastinate_app.task(queue=GRDF_QUEUE, lock=GRDF_SYNC_INFORMATIVES_LOCK)
async def grdf_sync_informatives_daily(*, timestamp: int) -> dict:
    """Daily sweep: published and informative consumptions of the 1M and MM
    meters, published consumptions of the JJ meters."""
    from app.services import grdf_sync as service

    if _sync_disabled("informative consumptions sweep"):
        return SKIPPED_SYNC_DISABLED
    async with require_session_factory()() as session:
        result = await service.sync_informatives_daily(session)
    logger.info("GRDF informative consumptions sweep finished: %s", result)
    return result
