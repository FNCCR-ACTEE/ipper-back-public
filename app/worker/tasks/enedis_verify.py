"""Enedis distributor verification tasks.

``verify_enedis_pdl`` checks one electricity PDL against the SGE
``consulterDonneesTechniquesContractuelles`` operation and stores the outcome
on the PDL (``distributeur``, ``est_communicant``); a point found by Enedis
under an active Enedis consent then chains into its full-history readings
backfill (see ``app.services.pdl_enedis.verify_pdl_distributor``).

``verify_enedis_op`` fans the verification out to every PRM-shaped
electricity PDL of an OP (deferred at Enedis consent creation): a consent
changes what SGE answers (the meter block, hence ``est_communicant``), so this
is the one place where already-verified PDLs are re-checked.

``verify_enedis_daily`` (periodic) runs the shared verification sweep over
the PDLs never verified, so existing rows re-enter the readings sync after
a deploy without an admin action.

Retry policy (``app.worker.retry.enedis_retry_strategy``): only transient
SGE failures are retried with exponential backoff; a job whose retries are
exhausted leaves the PDL untouched — the ``verify_enedis_pdls`` admin task
is the re-verification path.

Service modules are imported lazily inside the tasks: ``pdl_enedis`` pulls
``consentement`` which pulls ``enedis_sync``, and ``enedis_sync`` defers to
this module — a module-level import would only surface as a cycle on the
worker's cold import.
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectin_polymorphic

from app.core.settings import get_enedis_sge_settings
from app.models.pdl import PDL, PDLElectricite
from app.worker.app import procrastinate_app
from app.worker.retry import enedis_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

# Same queue as the readings sync so DTC and mesures calls share the SGE
# rate smoothing (kept as a literal: importing ``tasks.enedis_sync`` here
# would create an import cycle through the defer helpers).
ENEDIS_VERIFY_QUEUE = "enedis_sync"


@procrastinate_app.task(queue=ENEDIS_VERIFY_QUEUE, retry=enedis_retry_strategy())
async def verify_enedis_pdl(*, pdl_id: str) -> dict:
    """Verify one PDL against Enedis and store ``distributeur``/``est_communicant``.

    A PDL deleted or not of the electricity type at execution time is a
    silent no-op.

    The subclass columns (``est_communicant`` lives on ``pdl_electricite``) are
    loaded eagerly: the verification reads them after its commit, and an
    implicit lazy load under an ``AsyncSession`` raises ``MissingGreenlet``.
    """
    from app.services import pdl_enedis as pdl_enedis_service

    session_factory = require_session_factory()

    async with session_factory() as session:
        pdl = (
            await session.execute(
                select(PDL)
                .options(selectin_polymorphic(PDL, [PDLElectricite]))
                .where(PDL.id == uuid.UUID(pdl_id))
            )
        ).scalar_one_or_none()
        if pdl is None:
            logger.info("Enedis verification skipped: PDL %s not found", pdl_id)
            return {"pdl_id": pdl_id, "status": "skipped_pdl_not_found"}
        if not isinstance(pdl, PDLElectricite):
            logger.info(
                "Enedis verification skipped: PDL %s is not an electricity PDL",
                pdl_id,
            )
            return {"pdl_id": pdl_id, "status": "skipped_not_electricite"}

        outcome = await pdl_enedis_service.verify_pdl_distributor(session, pdl)

    logger.info("Enedis verification finished for PDL %s: %s", pdl_id, outcome)
    return {"pdl_id": pdl_id, **outcome.as_dict()}


@procrastinate_app.task(queue=ENEDIS_VERIFY_QUEUE)
async def verify_enedis_op(*, op_id: str) -> dict:
    """Fan the Enedis verification out to every PRM-shaped electricity PDL
    of an OP (Enedis consent creation hook).

    Already-verified PDLs are re-checked on purpose: without consent SGE
    omits the meter block, so their ``est_communicant`` was only declarative;
    the consented DTC call makes it authoritative and each verified Enedis
    PDL then chains into its still-pending readings backfill
    (``verify_pdl_distributor``). Per-PDL jobs are staggered by
    ``sync_defer_spacing_seconds`` to smooth the SGE call rate and
    deduplicated by a per-PDL queueing lock.
    """
    from app.services import enedis_sync as enedis_sync_service

    settings = get_enedis_sge_settings()
    session_factory = require_session_factory()

    async with session_factory() as session:
        rows = await enedis_sync_service.list_prm_electricity_pdl_ids(
            session, op_id=op_id, only_unverified=False
        )

    deferred = 0
    for index, (pdl_id, pdl_op_id) in enumerate(rows):
        if await enedis_sync_service.defer_pdl_verification(
            pdl_id,
            pdl_op_id,
            schedule_in_seconds=index * settings.sync_defer_spacing_seconds,
        ):
            deferred += 1

    logger.info(
        "Enedis verification fanned out for OP %s: %s/%s PDL jobs deferred",
        op_id,
        deferred,
        len(rows),
    )
    return {"op_id": op_id, "status": "fanned_out", "deferred": deferred}


@procrastinate_app.periodic(cron=get_enedis_sge_settings().verify_cron)
@procrastinate_app.task(queue=ENEDIS_VERIFY_QUEUE)
async def verify_enedis_daily(*, timestamp: int) -> dict:
    """Daily sweep: defer the Enedis verification of every PDL never verified.

    Same sweep as the ``verify_enedis_pdls`` admin task (shared service
    function, never forced). Already-verified PDLs are skipped via
    ``pdl.distributeur_verifie_at`` (a verification is only repeated at
    Enedis consent creation), so the sweep converges to a no-op. It is the safety net that fills
    ``distributeur`` on the PDLs existing before the column was introduced
    and re-queues any PDL whose creation-time verification exhausted its
    retries. Per-PDL queueing locks deduplicate overlapping manual and
    scheduled runs. ``timestamp`` is injected by the Procrastinate periodic
    scheduler.
    """
    from app.services import enedis_sync as enedis_sync_service

    if not get_enedis_sge_settings().sync_enabled:
        logger.info("Enedis daily verification skipped: sync disabled")
        return {"status": "skipped_sync_disabled"}

    session_factory = require_session_factory()

    async with session_factory() as session:
        result = await enedis_sync_service.verify_all_electricity_pdls(session)

    logger.info("Enedis daily verification sweep finished: %s", result)
    return {"status": "fanned_out", **result}
