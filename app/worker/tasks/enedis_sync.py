"""Consent-driven Enedis synchronization tasks.

Fan-out orchestration:

- ``sync_enedis_monthly`` (periodic, 1st of the month) defers one
  ``sync_enedis_op`` per active Enedis consent with the sliding window;
- ``backfill_enedis_weekly`` (periodic, weekly) defers one full-history
  ``sync_enedis_pdl`` per not-yet-backfilled PDL under an active Enedis
  consent (``pdl_sync_state.backfill_completed_at`` is the marker), same
  sweep as the ``backfill_enedis_consents`` admin task;
- ``sync_enedis_op`` (monthly sweep, dev backfill helper) defers one
  ``sync_enedis_pdl`` per *Enedis* PDL of the OP (14-digit PRM with
  ``distributeur='enedis'`` as set by the verification task — see
  ``app.worker.tasks.enedis_verify``; segment and ``est_communicant`` flag do
  not matter);
- ``sync_enedis_pdl`` ingests the readings of a single PDL. It re-checks the
  eligibility at execution time (same *Enedis PDL* rule), so a job
  deferred before the verification wrote ``distributeur`` — the creation
  hook in ``app.services.pdl`` — or for an ineligible PDL is a silent no-op.

Retry policy (``app.worker.retry.enedis_retry_strategy``): only transient
SGE failures are retried with exponential backoff; functional SGE errors
fail the job at once.

Backfill jobs carry ``backfill=True`` and use dedicated ``enedis-backfill-*``
queueing locks so they never collide with the monthly incremental jobs
(``enedis-sync-*``).

Consent is re-checked at execution time in both OP- and PDL-level tasks:
jobs still queued when a consent is revoked become silent no-ops, which is
how "stop collecting from the revocation date" is enforced without job
cancellation. Already-collected data is kept.

The same execution-time pattern carries the global kill switch
``ENEDIS_SGE_SYNC_ENABLED``: when it is off every task returns
``skipped_sync_disabled`` without touching SGE, so jobs left in the queue
are harmless. Deferring is blocked upstream in ``app.services.enedis_sync``.
"""

from datetime import date
import logging
import uuid

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.orm import selectin_polymorphic

from app.core.settings import get_enedis_sge_settings
from app.db.database import db
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.pdl import PDL, PDLElectricite
from app.services import enedis_sync as enedis_sync_service
from app.services.consentement import get_active_consentement_by_op_id
from app.worker.app import procrastinate_app
from app.worker.retry import enedis_retry_strategy


logger = logging.getLogger(__name__)

ENEDIS_SYNC_QUEUE = "enedis_sync"


def _sync_disabled() -> bool:
    """Whether the global Enedis kill switch (``ENEDIS_SGE_SYNC_ENABLED``) is off.

    Checked at execution time in every task so jobs already waiting in the
    queue become no-ops, exactly like the consent re-check does on revocation.
    """
    return not get_enedis_sge_settings().sync_enabled


def _require_session_factory():
    """Return the async session factory, or fail loudly if the worker is
    misconfigured (``connect_to_postgres()`` not run — see ``app.worker.run``).
    """
    if db.session_factory is None:
        raise RuntimeError(
            "Database session factory is not initialised in the worker process."
        )
    return db.session_factory


@procrastinate_app.task(queue=ENEDIS_SYNC_QUEUE)
async def sync_enedis_op(
    *, op_id: str, date_debut: str, date_fin: str, backfill: bool = False
) -> dict:
    """Fan a readings sync out to every Enedis PDL of an OP.

    No-ops if the OP no longer holds an active Enedis consent at execution
    time. Per-PDL jobs are staggered by ``sync_defer_spacing_seconds`` to
    smooth the SGE call rate, and deduplicated by a per-PDL queueing lock
    (backfill jobs use their own lock namespace). ``backfill`` must keep its
    default: jobs queued before the flag existed carry no such kwarg.
    """
    if _sync_disabled():
        logger.info("Enedis sync skipped for OP %s: sync disabled", op_id)
        return {"op_id": op_id, "status": "skipped_sync_disabled"}

    settings = get_enedis_sge_settings()
    session_factory = _require_session_factory()

    async with session_factory() as session:
        consent = await get_active_consentement_by_op_id(
            session, op_id, ConsentementProviderEnum.enedis
        )
        if consent is None:
            logger.info("Enedis sync skipped for OP %s: no active consent", op_id)
            return {"op_id": op_id, "status": "skipped_no_consent"}

        pdls = await enedis_sync_service.list_enedis_pdls(session, op_id)

    lock_prefix = "enedis-backfill-pdl-" if backfill else "enedis-sync-pdl-"
    deferred = 0
    for index, pdl in enumerate(pdls):
        try:
            await sync_enedis_pdl.configure(
                schedule_in={"seconds": index * settings.sync_defer_spacing_seconds},
                queueing_lock=f"{lock_prefix}{pdl.id}",
            ).defer_async(
                pdl_id=str(pdl.id),
                date_debut=date_debut,
                date_fin=date_fin,
                backfill=backfill,
            )
            deferred += 1
        except AlreadyEnqueued:
            logger.info("Enedis sync already queued for PDL %s (OP %s)", pdl.id, op_id)

    logger.info(
        "Enedis sync fanned out for OP %s: %s/%s PDL jobs deferred",
        op_id,
        deferred,
        len(pdls),
    )
    return {"op_id": op_id, "status": "fanned_out", "deferred": deferred}


@procrastinate_app.task(queue=ENEDIS_SYNC_QUEUE, retry=enedis_retry_strategy())
async def sync_enedis_pdl(
    *, pdl_id: str, date_debut: str, date_fin: str, backfill: bool = False
) -> dict:
    """Ingest the monthly readings of one PDL over ``[date_debut, date_fin)``.

    Re-checks the OP's active Enedis consent at execution time and no-ops if
    it was revoked meanwhile. The PDL eligibility is re-checked the same way
    (``is_enedis_pdl``: PRM, ``distributeur`` set by the verification task):
    a job deferred at creation before the verification ran, or for a PDL
    that turned out not to be connected to Enedis, is a silent no-op and
    never reaches SGE. Definitive
    SGE rejections are absorbed by ``sync_pdl_readings`` (recorded in
    ``pdl_sync_state``); only transient errors are retried by the strategy,
    any other failure is final. A successful ``backfill=True`` run marks the
    PDL as fully backfilled; the default must stay ``False`` (jobs queued
    before the flag existed carry no such kwarg).

    The subclass columns (``est_communicant`` lives on ``pdl_electricite``) are
    loaded eagerly: an implicit lazy load under an ``AsyncSession`` raises
    ``MissingGreenlet``.
    """
    if _sync_disabled():
        logger.info("Enedis sync skipped for PDL %s: sync disabled", pdl_id)
        return {"pdl_id": pdl_id, "status": "skipped_sync_disabled"}

    session_factory = _require_session_factory()

    async with session_factory() as session:
        pdl = await session.get(
            PDL,
            uuid.UUID(pdl_id),
            options=[selectin_polymorphic(PDL, [PDLElectricite])],
        )
        if pdl is None:
            logger.info("Enedis sync skipped: PDL %s not found", pdl_id)
            return {"pdl_id": pdl_id, "status": "skipped_pdl_not_found"}

        consent = await get_active_consentement_by_op_id(
            session, pdl.op_id, ConsentementProviderEnum.enedis
        )
        if consent is None:
            logger.info(
                "Enedis sync skipped for PDL %s: no active consent on OP %s",
                pdl_id,
                pdl.op_id,
            )
            return {"pdl_id": pdl_id, "status": "skipped_no_consent"}

        if not isinstance(pdl, PDLElectricite) or not enedis_sync_service.is_enedis_pdl(
            pdl
        ):
            logger.info(
                "Enedis sync skipped for PDL %s: not an Enedis PDL (distributeur=%s)",
                pdl_id,
                getattr(pdl, "distributeur", None),
            )
            return {"pdl_id": pdl_id, "status": "skipped_not_eligible"}

        result = await enedis_sync_service.sync_pdl_readings(
            session,
            pdl,
            date.fromisoformat(date_debut),
            date.fromisoformat(date_fin),
            backfill=backfill,
        )

    logger.info("Enedis sync finished for PDL %s: %s", pdl_id, result)
    return {"pdl_id": pdl_id, **result}


@procrastinate_app.periodic(cron=get_enedis_sge_settings().sync_cron)
@procrastinate_app.task(queue=ENEDIS_SYNC_QUEUE)
async def sync_enedis_monthly(*, timestamp: int) -> dict:
    """Monthly sweep: defer one OP-level sync per active Enedis consent.

    Uses the sliding re-fetch window (``sync_window_months`` complete months)
    so later Enedis corrections of recent readings reach the database.
    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    if _sync_disabled():
        logger.info("Enedis monthly sync skipped: sync disabled")
        return {"status": "skipped_sync_disabled", "deferred": 0, "total": 0}

    settings = get_enedis_sge_settings()
    session_factory = _require_session_factory()

    async with session_factory() as session:
        stmt = select(ConsentementCollecte.op_id).where(
            ConsentementCollecte.provider == ConsentementProviderEnum.enedis.value,
            ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
        )
        op_ids = list((await session.execute(stmt)).scalars())

    date_debut, date_fin = enedis_sync_service.compute_sliding_window(
        date.today(), settings.sync_window_months
    )

    deferred = 0
    for op_id in op_ids:
        try:
            await sync_enedis_op.configure(
                queueing_lock=f"enedis-sync-op-{op_id}"
            ).defer_async(
                op_id=op_id,
                date_debut=date_debut.isoformat(),
                date_fin=date_fin.isoformat(),
            )
            deferred += 1
        except AlreadyEnqueued:
            logger.info("Enedis sync already queued for OP %s", op_id)

    logger.info(
        "Enedis monthly sync: %s/%s OP jobs deferred (window %s..%s)",
        deferred,
        len(op_ids),
        date_debut,
        date_fin,
    )
    return {"status": "fanned_out", "deferred": deferred, "total": len(op_ids)}


@procrastinate_app.periodic(cron=get_enedis_sge_settings().backfill_cron)
@procrastinate_app.task(queue=ENEDIS_SYNC_QUEUE)
async def backfill_enedis_weekly(*, timestamp: int) -> dict:
    """Weekly sweep: defer a full-history backfill for every not-yet-backfilled
    PDL under an active Enedis consent.

    Same sweep as the ``backfill_enedis_consents`` admin task (shared service
    function). Already-backfilled PDLs are skipped via
    ``pdl_sync_state.backfill_completed_at``, so the sweep converges to a
    no-op; per-PDL queueing locks deduplicate overlapping manual and
    scheduled runs. ``timestamp`` is injected by the Procrastinate periodic
    scheduler.
    """
    if _sync_disabled():
        logger.info("Enedis weekly backfill skipped: sync disabled")
        return {"status": "skipped_sync_disabled"}

    session_factory = _require_session_factory()

    async with session_factory() as session:
        result = await enedis_sync_service.backfill_all_consented_ops(session)

    logger.info("Enedis weekly backfill sweep finished: %s", result)
    return {"status": "fanned_out", **result}
