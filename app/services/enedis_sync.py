"""Consent-driven Enedis readings synchronization.

Bridges the SGE transport layer (``consulter_mesures_mensuelles``) and the
persistence layer (``upsert_from_api``) for the collection jobs:

- pure window helpers (backfill window, monthly sliding window, chunking);
- ``sync_pdl_readings``, the per-PDL ingestion driven by the worker tasks;
- the "Enedis PDL" eligibility predicate shared by every sync selection
  (14-digit PRM whose ``distributeur='enedis'`` was set by the verification
  task — segment and ``est_communicant`` flag do not matter, SGE decides per
  point what it can serve);
- defer helpers used by the HTTP-facing services (consent creation, PDL
  creation) to enqueue jobs without ever failing the request.

Consent gating happens in the worker tasks at execution time, not here: this
module assumes the caller already decided the sync should run. The global
kill switch ``ENEDIS_SGE_SYNC_ENABLED`` is the exception: the defer helpers
and the backfill sweep honour it so no job is ever enqueued while the
collection is suspended.
"""

from datetime import UTC, date, datetime
import logging
import re
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.pattern import ENEDIS_PRM_PATTERN
from app.core.settings import get_enedis_sge_settings
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.enedis_mesure_type import EnedisMesureTypeEnum
from app.exceptions.base import BaseError
from app.exceptions.enedis import (
    ENEDIS_INDEX_FALLBACK_TRIGGERS,
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgeMeasureUnavailableError,
    EnedisSgePointNotFoundError,
)
from app.integrations.enedis.index_service import (
    LectureIndex,
    consulter_index_lectures,
    index_vers_mesures_mensuelles,
)
from app.integrations.enedis.mesures_service import (
    MesureMensuelle,
    consulter_mesures_mensuelles,
    history_floor,
)
from app.models.consentement_collecte import ConsentementCollecte
from app.models.pdl import PDL, PDLElectricite
from app.models.pdl_sync_state import PDLSyncState
from app.services.consommation_pdl import ReleveAPI, UpsertAPIResult, upsert_from_api


logger = logging.getLogger(__name__)

#: SGE codes recorded in pdl_sync_state for non-retryable per-PDL rejections.
_SGE_CODE_CONSENT_REFUSED = "SGT4G2"
_SGE_CODE_POINT_NOT_FOUND = "SGT4F6"

#: Value stored in ``pdl.distributeur`` once a connection with Enedis is
#: established (verification task).
DISTRIBUTEUR_ENEDIS = ConsentementProviderEnum.enedis.value


def is_prm_identifier(pdl_identifier: str | None) -> bool:
    """Whether an identifier has the Enedis PRM shape (14 digits)."""
    return (
        bool(pdl_identifier)
        and re.fullmatch(ENEDIS_PRM_PATTERN, pdl_identifier) is not None
    )


def prm_electricity_pdl_predicate():
    """SQL predicate: electricity PDL whose identifier is a 14-digit PRM —
    the only PDLs that can be verified against Enedis SGE."""
    return PDLElectricite.pdl_identifier.regexp_match(ENEDIS_PRM_PATTERN)


def pdl_never_verified_predicate():
    """SQL predicate: PDL never checked against Enedis SGE DTC.

    A verification never expires (a non-error DTC answer settles the
    distributor for good), so the sweeps only pick unstamped PDLs unless
    explicitly forced."""
    return PDLElectricite.distributeur_verifie_at.is_(None)


def enedis_pdl_predicate():
    """SQL predicate: electricity PDL eligible for the Enedis readings sync.

    A 14-digit PRM whose connection with Enedis was established by the
    verification task (``distributeur = 'enedis'``). Neither the segment nor
    the ``est_communicant`` flag gates the sync (decision of 2026-09-22): SGE
    answers per point what it can serve, and a point without any readings
    is recorded as such in ``pdl_sync_state``. Other distributors are out
    of scope.
    """
    return and_(
        prm_electricity_pdl_predicate(),
        PDLElectricite.distributeur == DISTRIBUTEUR_ENEDIS,
    )


def is_enedis_pdl(pdl: PDLElectricite) -> bool:
    """Python twin of ``enedis_pdl_predicate`` for loaded objects."""
    return (
        is_prm_identifier(pdl.pdl_identifier)
        and pdl.distributeur == DISTRIBUTEUR_ENEDIS
    )


def mesures_to_releves(mesures: list[MesureMensuelle]) -> list[ReleveAPI]:
    """Map SGE monthly measures onto the persistence-layer reading shape.

    The raw SGE nature code is passed through untouched: normalization onto
    the stored 'B'/'E' domain is the responsibility of ``upsert_from_api``.
    """
    return [
        ReleveAPI(
            annee=mesure.annee,
            mois=mesure.mois,
            valeur=mesure.valeur_kwh,
            nature=mesure.nature,
        )
        for mesure in mesures
    ]


def first_of_current_month(today: date) -> date:
    return today.replace(day=1)


def months_back(d: date, months: int) -> date:
    """Return the first day of the month ``months`` before ``d``'s month."""
    year, month_index = divmod(d.year * 12 + (d.month - 1) - months, 12)
    return date(year, month_index + 1, 1)


def compute_backfill_window(today: date) -> tuple[date, date]:
    """Full-history window used when a consent is granted or a PDL created.

    Ends on the first day of the current month (exclusive upper bound), so the
    window covers up to and including the last complete month. The start is
    clamped to ``history_floor``: SGE rejects as a whole any request window
    starting before its rolling history depth, so an unclamped
    ``sync_start_date`` would make the oldest chunk always fail.
    """
    settings = get_enedis_sge_settings()
    debut = max(settings.sync_start_date, history_floor(today))
    return debut, first_of_current_month(today)


def compute_sliding_window(today: date, months: int) -> tuple[date, date]:
    """Monthly re-fetch window: the last ``months`` complete months.

    Re-reading recent months lets later Enedis corrections (estimated 'E'
    readings replaced by real 'B' ones) reach the database.
    """
    fin = first_of_current_month(today)
    return months_back(fin, months), fin


def iter_chunks(
    date_debut: date, date_fin: date, chunk_months: int
) -> list[tuple[date, date]]:
    """Split ``[date_debut, date_fin)`` into chunks of at most ``chunk_months``
    months, ordered from the most recent to the oldest.

    Newest-first ordering makes the SGE history-depth rejection a natural
    stop condition: recent chunks are ingested before an old chunk exceeds
    the provider's depth limit.
    """
    chunks: list[tuple[date, date]] = []
    end = date_fin
    while end > date_debut:
        start = max(date_debut, months_back(end, chunk_months))
        chunks.append((start, end))
        end = start
    return chunks


async def list_enedis_pdls(db: AsyncSession, op_id: str) -> list[PDLElectricite]:
    """Electricity PDLs of an OP eligible for the Enedis readings sync
    (``enedis_pdl_predicate``).

    No mandate filtering: SGE still rejects ineligible points per PDL
    (consent refused, unknown point) and those rejections are recorded in
    ``pdl_sync_state`` so operators can see why a PDL has no data.
    """
    stmt = (
        select(PDLElectricite)
        .where(PDLElectricite.op_id == op_id, enedis_pdl_predicate())
        .order_by(PDLElectricite.id)
    )
    return list((await db.execute(stmt)).scalars())


async def list_prm_electricity_pdl_ids(
    db: AsyncSession, op_id: str | None = None, *, only_unverified: bool = False
) -> list[tuple[UUID, str]]:
    """``(pdl_id, op_id)`` of the electricity PDLs that can be verified
    against Enedis (14-digit PRM), optionally restricted to one OP and/or to
    the PDLs never verified (``pdl_never_verified_predicate``)."""
    stmt = (
        select(PDLElectricite.id, PDLElectricite.op_id)
        .where(prm_electricity_pdl_predicate())
        .order_by(PDLElectricite.op_id, PDLElectricite.id)
    )
    if op_id is not None:
        stmt = stmt.where(PDLElectricite.op_id == op_id)
    if only_unverified:
        stmt = stmt.where(pdl_never_verified_predicate())
    return [(pdl_id, pdl_op_id) for pdl_id, pdl_op_id in (await db.execute(stmt)).all()]


async def count_prm_electricity_pdls(db: AsyncSession, op_id: str | None = None) -> int:
    """Number of electricity PDLs that can be verified against Enedis
    (14-digit PRM), verified or not, optionally restricted to one OP."""
    stmt = select(func.count(PDLElectricite.id)).where(prm_electricity_pdl_predicate())
    if op_id is not None:
        stmt = stmt.where(PDLElectricite.op_id == op_id)
    return (await db.execute(stmt)).scalar_one()


async def upsert_sync_state(
    db: AsyncSession,
    pdl_id: UUID,
    *,
    window: tuple[date, date],
    success: bool,
    error: str | None = None,
    sge_code: str | None = None,
    provider: ConsentementProviderEnum = ConsentementProviderEnum.enedis,
    backfill: bool = False,
    readings_source: str | None = None,
) -> None:
    """Record the outcome of a sync attempt on the per-PDL watermark row.

    ``backfill`` marks a successful attempt as a completed full-history
    backfill (``backfill_completed_at``), which excludes the PDL from later
    weekly backfill sweeps. Failed attempts never set the marker.
    ``readings_source`` (``EnedisMesureTypeEnum``) is the SGE measure type
    that produced the readings of a successful attempt; ``None`` keeps the
    previously known source (an attempt without readings must not forget
    that the PDL is INDEX-fed).
    """
    state = await get_sync_state(db, pdl_id, provider)
    if state is None:
        state = PDLSyncState(pdl_id=pdl_id, provider=provider.value)
        db.add(state)

    now = datetime.now(UTC)
    state.last_attempt_at = now
    state.last_error = error
    # Bounded column: SGE codes fit, a longer provider code (GRDF relays
    # OAuth2 and upstream codes) is cut, the detail stays in ``last_error``.
    max_length = PDLSyncState.last_sge_code.type.length
    state.last_sge_code = sge_code[:max_length] if sge_code else None
    state.last_window_debut_date = window[0]
    state.last_window_fin_date = window[1]
    if success:
        state.last_success_at = now
        if backfill:
            state.backfill_completed_at = now
        if readings_source is not None:
            state.readings_source = readings_source
    await db.commit()


async def sync_pdl_readings(
    db: AsyncSession,
    pdl: PDL,
    date_debut: date,
    date_fin: date,
    *,
    backfill: bool = False,
) -> dict:
    """Fetch and persist the monthly readings of one PDL over a window.

    The window is chunked newest-first (``sync_chunk_months`` per SGE call)
    so one failing sub-range does not lose the progress of the others:

    - history-depth rejection (SGT4L8/SGT5O9): expected on old chunks — stop
      iterating toward the past, keep what newer chunks already ingested;
    - consent refused (SGT4G2) / unknown point (SGT4F6) / no measure of the
      requested type (SGT4G3, SGT4M9, SGT4N8, SGT4Q1) that the INDEX fallback
      below could not make up for: definitive for this PDL — recorded in
      ``pdl_sync_state``, no retry, no task failure;
    - transient errors (timeout, generic SGE/network failure): recorded then
      re-raised so the Procrastinate retry strategy takes over.

    A successful run with ``backfill=True`` marks the PDL's full history as
    ingested (``backfill_completed_at``); a history-depth clamp still counts
    as complete since the skipped older chunks are forever unfetchable.

    INDEX fallback (C1-C4 meters, ``ENEDIS_SGE_INDEX_FALLBACK_ENABLED``):
    when the newest chunk answers "no measure of this type" (or nothing at
    all, ``ENEDIS_SGE_INDEX_FALLBACK_ON_EMPTY``), the cumulative index
    readings are probed; if they yield months, every chunk of the run is
    read as INDEX and the readings are converted once at the end (a reading
    period straddling two chunks is not lost). One source per PDL per run.
    The source is remembered in ``pdl_sync_state.readings_source``: monthly
    sliding runs of an INDEX-fed PDL skip the ENERGIE call, backfill runs
    re-probe ENERGIE first (meter replaced by a Linky), and so does a monthly
    run whose INDEX readings dried up. When INDEX has nothing either, the
    ENERGIE refusal stands and is recorded like any other rejection.
    """
    settings = get_enedis_sge_settings()
    totals = UpsertAPIResult()
    history_clamped = False
    window = (date_debut, date_fin)
    index_source = EnedisMesureTypeEnum.index.value

    source: str | None = None
    if settings.index_fallback_enabled and not backfill:
        state = await get_sync_state(db, pdl.id)
        if state is not None and state.readings_source == index_source:
            source = index_source
            logger.info(
                "Enedis sync PDL %s: INDEX source remembered, ENERGIE skipped",
                pdl.pdl_identifier,
            )

    energie_months_seen = False
    index_probed_empty = False
    lectures: list[LectureIndex] = []
    index_window_debut: date | None = None

    async def _index_lectures(chunk_debut: date, chunk_fin: date) -> list[LectureIndex]:
        try:
            return await consulter_index_lectures(
                pdl.pdl_identifier, chunk_debut, chunk_fin
            )
        except EnedisSgeMeasureUnavailableError as exc:
            logger.info(
                "SGE index unavailable for PDL %s on %s..%s (%s)",
                pdl.pdl_identifier,
                chunk_debut,
                chunk_fin,
                exc.code,
            )
            return []

    async def _fetch_chunk(
        chunk_debut: date, chunk_fin: date
    ) -> tuple[list[MesureMensuelle] | None, list[LectureIndex] | None]:
        """``(mesures, None)`` for an ENERGIE chunk, ``(None, lectures)`` for
        an INDEX one. When the INDEX probe is empty too, an ENERGIE refusal
        is re-raised and an empty ENERGIE answer yields ``([], None)``."""
        nonlocal source, index_probed_empty
        if source == index_source:
            chunk_lectures = await _index_lectures(chunk_debut, chunk_fin)
            if chunk_lectures or lectures:
                return None, chunk_lectures
            # Remembered source without readings any more: start over.
            source = None

        refusal: BaseError | None = None
        try:
            mesures = await consulter_mesures_mensuelles(
                pdl_identifier=pdl.pdl_identifier,
                date_debut=chunk_debut,
                date_fin=chunk_fin,
            )
        except ENEDIS_INDEX_FALLBACK_TRIGGERS as exc:
            if not settings.index_fallback_enabled or energie_months_seen:
                raise
            refusal = exc
            trigger = exc.code or "FAULT"
        else:
            if (
                mesures
                or not settings.index_fallback_enabled
                or not settings.index_fallback_on_empty
                or energie_months_seen
                or index_probed_empty
            ):
                return mesures, None
            trigger = "EMPTY"

        chunk_lectures = await _index_lectures(chunk_debut, chunk_fin)
        probe = index_vers_mesures_mensuelles(
            chunk_lectures, chunk_debut, chunk_fin, pdl.pdl_identifier
        )
        if probe:
            source = index_source
            logger.info(
                "Enedis sync PDL %s: INDEX fallback engaged (trigger=%s, %s "
                "month(s) in chunk %s..%s)",
                pdl.pdl_identifier,
                trigger,
                len(probe),
                chunk_debut,
                chunk_fin,
            )
            return None, chunk_lectures
        index_probed_empty = True
        logger.info(
            "Enedis sync PDL %s: INDEX probe empty (trigger=%s) on chunk %s..%s",
            pdl.pdl_identifier,
            trigger,
            chunk_debut,
            chunk_fin,
        )
        if refusal is not None:
            raise refusal
        return [], None

    for chunk_debut, chunk_fin in iter_chunks(
        date_debut, date_fin, settings.sync_chunk_months
    ):
        try:
            mesures, chunk_lectures = await _fetch_chunk(chunk_debut, chunk_fin)
        except EnedisSgeHistoryDepthError:
            logger.info(
                "SGE history depth reached for PDL %s at chunk %s..%s; "
                "keeping newer chunks",
                pdl.pdl_identifier,
                chunk_debut,
                chunk_fin,
            )
            history_clamped = True
            break
        except Exception as exc:
            if (
                isinstance(exc, ENEDIS_INDEX_FALLBACK_TRIGGERS)
                and settings.index_fallback_enabled
                and energie_months_seen
            ):
                # ENERGIE data already flowed on newer chunks: the point was
                # commissioned inside the window, older chunks are
                # unfetchable — same outcome as a history-depth clamp.
                history_clamped = True
                break
            sge_code = _rejection_code(exc)
            await upsert_sync_state(
                db,
                pdl.id,
                window=window,
                success=False,
                error=exc.message if sge_code else str(exc),
                sge_code=sge_code,
            )
            if sge_code is None:
                raise
            logger.warning(
                "SGE rejected PDL %s (%s): %s",
                pdl.pdl_identifier,
                sge_code,
                exc.message,
            )
            return {
                "status": "rejected",
                "sge_code": sge_code,
                "source": source,
                **totals.__dict__,
            }

        if chunk_lectures is not None:
            lectures.extend(chunk_lectures)
            index_window_debut = chunk_debut
            continue
        if mesures:
            energie_months_seen = True
            _add_totals(
                totals, await upsert_from_api(db, pdl.id, mesures_to_releves(mesures))
            )

    if source == index_source and lectures and index_window_debut is not None:
        mesures = index_vers_mesures_mensuelles(
            lectures, index_window_debut, date_fin, pdl.pdl_identifier
        )
        _add_totals(
            totals, await upsert_from_api(db, pdl.id, mesures_to_releves(mesures))
        )

    effective_source = source or (
        EnedisMesureTypeEnum.energie.value if energie_months_seen else None
    )
    status = "history_clamped" if history_clamped else "success"
    await upsert_sync_state(
        db,
        pdl.id,
        window=window,
        success=True,
        backfill=backfill,
        readings_source=effective_source,
    )
    return {"status": status, "source": effective_source, **totals.__dict__}


def _rejection_code(exc: Exception) -> str | None:
    """SGE code of a definitive per-PDL rejection, ``None`` for any other error."""
    if isinstance(exc, EnedisSgeMeasureUnavailableError):
        return exc.code
    if isinstance(exc, EnedisSgeConsentRefusedError):
        return _SGE_CODE_CONSENT_REFUSED
    if isinstance(exc, EnedisSgePointNotFoundError):
        return _SGE_CODE_POINT_NOT_FOUND
    return None


def _add_totals(totals: UpsertAPIResult, result: UpsertAPIResult) -> None:
    totals.created += result.created
    totals.updated += result.updated
    totals.unchanged += result.unchanged
    totals.ignored += result.ignored


async def defer_op_backfill(op_id: str) -> bool:
    """Enqueue a full-history sync of the Enedis PDLs of an OP.

    Deferring must never raise into the HTTP flow: if the Procrastinate
    connector is unavailable the job is dropped and logged rather than
    failing the request. A per-OP ``queueing_lock`` makes the defer
    idempotent while a job for the same OP is still waiting; the lock is
    distinct from the monthly sweep's so a queued incremental sync never
    swallows a backfill (or vice versa).

    Returns True when a job was newly deferred, False when it was already
    queued, the sync is globally disabled, or the defer failed.
    """
    from procrastinate.exceptions import AlreadyEnqueued

    from app.worker.tasks.enedis_sync import sync_enedis_op

    if not get_enedis_sge_settings().sync_enabled:
        logger.info("Enedis backfill not deferred for OP %s: sync disabled", op_id)
        return False

    date_debut, date_fin = compute_backfill_window(date.today())
    try:
        await sync_enedis_op.configure(
            queueing_lock=f"enedis-backfill-op-{op_id}"
        ).defer_async(
            op_id=op_id,
            date_debut=date_debut.isoformat(),
            date_fin=date_fin.isoformat(),
            backfill=True,
        )
    except AlreadyEnqueued:
        logger.info("Enedis sync already queued for OP %s", op_id)
        return False
    except Exception:
        logger.exception("Failed to defer Enedis backfill for OP %s", op_id)
        return False
    return True


async def defer_mock_conso_backfills(
    session: AsyncSession, op_ids: list[str] | None = None
) -> dict:
    """Defer a full-history backfill for every OP with an active Enedis consent.

    Dev helper behind ``make fill-conso-data`` and the ``/dev-data/fill-conso``
    endpoint: intended to run against the SGE mock only (callers enforce the
    ``ENEDIS_SGE_MOCK_ENABLED`` guard). Assumes the Procrastinate connector is
    already open (API lifespan, or the CLI's own ``open_async``).

    Returns the OP ids split by defer outcome: newly deferred vs already
    queued or failed (``defer_op_backfill`` never raises).
    """
    stmt = select(ConsentementCollecte.op_id).where(
        ConsentementCollecte.provider == ConsentementProviderEnum.enedis.value,
        ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
    )
    if op_ids:
        stmt = stmt.where(ConsentementCollecte.op_id.in_(op_ids))
    consented_op_ids = list((await session.execute(stmt)).scalars())

    deferred: list[str] = []
    already_queued: list[str] = []
    for op_id in consented_op_ids:
        if await defer_op_backfill(op_id):
            deferred.append(op_id)
        else:
            already_queued.append(op_id)

    return {"deferred_op_ids": deferred, "already_queued_op_ids": already_queued}


def _pending_backfill_pdls_stmt(
    pdl_id: UUID | None = None, *, op_id: str | None = None
):
    """Communicating Enedis PDLs under an active Enedis consent whose full
    history was never successfully backfilled (no sync-state row, or marker
    not set). ``pdl_id`` restricts the selection to one PDL, ``op_id`` to
    one OP."""
    stmt = (
        select(PDLElectricite.id, PDLElectricite.op_id)
        .join(
            ConsentementCollecte,
            and_(
                ConsentementCollecte.op_id == PDLElectricite.op_id,
                ConsentementCollecte.provider == ConsentementProviderEnum.enedis.value,
                ConsentementCollecte.status
                == ConsentementCollecteStatutEnum.active.value,
            ),
        )
        .outerjoin(
            PDLSyncState,
            and_(
                PDLSyncState.pdl_id == PDLElectricite.id,
                PDLSyncState.provider == ConsentementProviderEnum.enedis.value,
            ),
        )
        .where(
            PDLSyncState.backfill_completed_at.is_(None),
            enedis_pdl_predicate(),
        )
        .order_by(PDLElectricite.op_id, PDLElectricite.id)
    )
    if pdl_id is not None:
        stmt = stmt.where(PDLElectricite.id == pdl_id)
    if op_id is not None:
        stmt = stmt.where(PDLElectricite.op_id == op_id)
    return stmt


async def get_sync_state(
    db: AsyncSession,
    pdl_id: UUID,
    provider: ConsentementProviderEnum = ConsentementProviderEnum.enedis,
) -> PDLSyncState | None:
    """Watermark row of a PDL for a provider, ``None`` before the first attempt."""
    stmt = select(PDLSyncState).where(
        PDLSyncState.pdl_id == pdl_id,
        PDLSyncState.provider == provider.value,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def count_pending_backfill_pdls(db: AsyncSession, op_id: str) -> int:
    """Number of PDLs of an OP still awaiting their full-history backfill."""
    stmt = select(func.count()).select_from(
        _pending_backfill_pdls_stmt(op_id=op_id).subquery()
    )
    return (await db.execute(stmt)).scalar_one()


async def is_backfill_pending(db: AsyncSession, pdl_id: UUID) -> bool:
    """Whether a PDL is eligible for, and still awaiting, its full-history
    backfill (Enedis PDL, active consent, marker not set)."""
    return (
        await db.execute(_pending_backfill_pdls_stmt(pdl_id=pdl_id))
    ).first() is not None


async def backfill_all_consented_ops(session: AsyncSession) -> dict:
    """Defer a full-history backfill for every not-yet-backfilled PDL under an
    active Enedis consent.

    Shared sweep behind the ``backfill_enedis_consents`` admin task and the
    weekly periodic task. PDLs whose backfill already completed
    (``pdl_sync_state.backfill_completed_at``) are skipped — incremental
    catch-up is ``sync_enedis_monthly``'s job — so repeated sweeps converge
    to a no-op instead of re-fetching years of readings from SGE. Jobs are
    staggered globally by ``sync_defer_spacing_seconds`` to smooth the SGE
    call rate.
    """
    settings = get_enedis_sge_settings()
    if not settings.sync_enabled:
        logger.info("Enedis backfill sweep skipped: sync disabled")
        return {"total_ops": 0, "total_pdls": 0, "deferred": 0}

    rows = (await session.execute(_pending_backfill_pdls_stmt())).all()

    deferred = 0
    for index, (pdl_id, op_id) in enumerate(rows):
        if await defer_pdl_backfill(
            pdl_id,
            op_id,
            schedule_in_seconds=index * settings.sync_defer_spacing_seconds,
        ):
            deferred += 1

    total_ops = len({op_id for _, op_id in rows})
    logger.info(
        "Enedis consents backfill sweep: %s/%s PDL jobs deferred across %s OPs",
        deferred,
        len(rows),
        total_ops,
    )
    return {"total_ops": total_ops, "total_pdls": len(rows), "deferred": deferred}


async def defer_pdl_backfill(
    pdl_id: UUID, op_id: str, *, schedule_in_seconds: int = 0
) -> bool:
    """Enqueue a full-history sync of a single PDL: creation hook (declared
    eligibility, re-checked by the task at execution time), verification
    chain, or picked up by the weekly sweep. Same never-raise contract and
    return semantics as ``defer_op_backfill``."""
    from procrastinate.exceptions import AlreadyEnqueued

    from app.worker.tasks.enedis_sync import sync_enedis_pdl

    if not get_enedis_sge_settings().sync_enabled:
        logger.info("Enedis backfill not deferred for PDL %s: sync disabled", pdl_id)
        return False

    date_debut, date_fin = compute_backfill_window(date.today())
    try:
        await sync_enedis_pdl.configure(
            schedule_in={"seconds": schedule_in_seconds},
            queueing_lock=f"enedis-backfill-pdl-{pdl_id}",
        ).defer_async(
            pdl_id=str(pdl_id),
            date_debut=date_debut.isoformat(),
            date_fin=date_fin.isoformat(),
            backfill=True,
        )
    except AlreadyEnqueued:
        logger.info("Enedis sync already queued for PDL %s (OP %s)", pdl_id, op_id)
        return False
    except Exception:
        logger.exception(
            "Failed to defer Enedis backfill for PDL %s (OP %s)", pdl_id, op_id
        )
        return False
    return True


async def defer_pdl_verification(
    pdl_id: UUID, op_id: str, *, schedule_in_seconds: int = 0
) -> bool:
    """Enqueue the Enedis verification of a single PDL (creation hook, OP
    fan-out, admin sweep). Same never-raise contract and return semantics as
    ``defer_pdl_backfill``."""
    from procrastinate.exceptions import AlreadyEnqueued

    from app.worker.tasks.enedis_verify import verify_enedis_pdl

    try:
        await verify_enedis_pdl.configure(
            schedule_in={"seconds": schedule_in_seconds},
            queueing_lock=f"enedis-verify-pdl-{pdl_id}",
        ).defer_async(pdl_id=str(pdl_id))
    except AlreadyEnqueued:
        logger.info(
            "Enedis verification already queued for PDL %s (OP %s)", pdl_id, op_id
        )
        return False
    except Exception:
        logger.exception(
            "Failed to defer Enedis verification for PDL %s (OP %s)", pdl_id, op_id
        )
        return False
    return True


async def defer_op_verification(op_id: str) -> bool:
    """Enqueue the Enedis verification of every PRM-shaped electricity PDL of
    an OP (consent creation hook). Each verified Enedis PDL chains
    into its readings backfill. Same never-raise contract as
    ``defer_op_backfill``."""
    from procrastinate.exceptions import AlreadyEnqueued

    from app.worker.tasks.enedis_verify import verify_enedis_op

    try:
        await verify_enedis_op.configure(
            queueing_lock=f"enedis-verify-op-{op_id}"
        ).defer_async(op_id=op_id)
    except AlreadyEnqueued:
        logger.info("Enedis verification already queued for OP %s", op_id)
        return False
    except Exception:
        logger.exception("Failed to defer Enedis verification for OP %s", op_id)
        return False
    return True


async def verify_all_electricity_pdls(
    session: AsyncSession, *, force: bool = False
) -> dict:
    """Defer the Enedis verification of the PRM-shaped electricity PDLs.

    Sweep behind the ``verify_enedis_pdls`` admin task: fills the computed
    ``distributeur``/``est_communicant`` fields of existing PDLs (deployment
    backfill). A verification is only repeated at Enedis consent creation
    (``verify_enedis_op``), so only PDLs never verified
    (``distributeur_verifie_at`` NULL) are picked and repeated sweeps
    converge to a no-op; ``force`` re-checks every PRM PDL (``est_communicant``
    can change when a meter is replaced). Jobs are staggered by
    ``sync_defer_spacing_seconds`` to smooth the SGE call rate; each
    verified Enedis PDL chains into its readings backfill when still
    pending.
    """
    rows = await list_prm_electricity_pdl_ids(session, only_unverified=not force)
    skipped = await count_prm_electricity_pdls(session) - len(rows)
    settings = get_enedis_sge_settings()

    deferred = 0
    for index, (pdl_id, op_id) in enumerate(rows):
        if await defer_pdl_verification(
            pdl_id,
            op_id,
            schedule_in_seconds=index * settings.sync_defer_spacing_seconds,
        ):
            deferred += 1

    total_ops = len({op_id for _, op_id in rows})
    logger.info(
        "Enedis verification sweep: %s/%s PDL jobs deferred across %s OPs"
        " (%s already-verified PDL skipped)",
        deferred,
        len(rows),
        total_ops,
        skipped,
    )
    return {
        "total_ops": total_ops,
        "total_pdls": len(rows),
        "deferred": deferred,
        "skipped_verified": skipped,
    }
