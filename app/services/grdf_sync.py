"""GRDF ADICT consumption collection: windows, per-PDL sync and sweeps.

Gas twin of ``app.services.enedis_sync``. The published consumptions (5
years of history) and, for the 1M and MM meters, the informative daily ones
(3 years) of a PCE are fetched over a window, aggregated per calendar month
(``app.services.grdf_conso_mapping``) and merged into ``consommation_pdl``
with ``api_provider='grdf'``. The outcome of every attempt is recorded in
``pdl_sync_state`` (``provider='grdf'``).

GRDF only serves a PCE holding an ``Active`` access right, within the
perimeter of that right: the windows are clamped to it.

Cadences: the 6M meters once a month, every other meter once a day. A 1M
or MM meter (or one whose frequency is not known yet) is always synced with
both families in the same run: the monthly rule (exact definitive published
block, else informative sum, else prorata) is only right when it sees both
streams, and ``upsert_from_api`` overwrites any differing value, so two
single-family runs would undo each other month after month. The ADICT
workshop (v1.10 p. 32) only asks for the published data of those meters once
a month: the extra daily call is the price of that consistency.

The worker tasks are imported lazily inside the ``defer_*`` helpers: they
import this module, a module-level import would be a cycle on the worker's
cold import.
"""

from datetime import date, timedelta
import logging
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import SYSTEM_ACTOR_GRDF
from app.constants.grdf import (
    GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
)
from app.core.settings import get_grdf_adict_settings
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.grdf_frequence_releve import GrdfFrequenceReleveEnum
from app.exceptions.grdf import (
    GrdfDroitAccesNotFoundError,
    GrdfDroitAccesRequiredError,
    GrdfError,
    GrdfHistoryDepthError,
    GrdfPceNotFoundError,
)
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.error_mapping import HORS_PERIMETRE_CODES
from app.integrations.grdf.factory import get_grdf_adict_client
from app.integrations.grdf.model import PeriodeQuery, ReleveConso
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDLGazNaturel
from app.models.pdl_sync_state import PDLSyncState
from app.services import grdf_droit_acces as grdf_droit_acces_service
from app.services.consommation_pdl import UpsertAPIResult, upsert_from_api
from app.services.consommation_pdl_enedis import fetch_consommations_lock
from app.services.enedis_sync import (
    first_of_current_month,
    iter_chunks,
    months_back,
    upsert_sync_state,
)
from app.services.grdf_conso_mapping import FREQUENCES_INFORMATIVES, releves_to_mensuel
from app.utils.date import add_years


logger = logging.getLogger(__name__)

PROVIDER = ConsentementProviderEnum.grdf

FAMILLE_PUBLIEES = "publiees"
FAMILLE_INFORMATIVES = "informatives"
FAMILLES = (FAMILLE_PUBLIEES, FAMILLE_INFORMATIVES)

FREQUENCE_6M = GrdfFrequenceReleveEnum.semestrielle.code_grdf
FREQUENCE_1M = GrdfFrequenceReleveEnum.mensuelle.code_grdf
FREQUENCE_MM = GrdfFrequenceReleveEnum.mensuelle_telereleve.code_grdf
FREQUENCE_JJ = GrdfFrequenceReleveEnum.journaliere.code_grdf

#: History GRDF keeps per data family, in years.
_HISTORY_YEARS = {
    FAMILLE_PUBLIEES: GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
    FAMILLE_INFORMATIVES: GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
}
#: Days GRDF needs to publish a gas day (ADICT workshop v1.10 p. 25):
#: informative data at D+3 (1M) and D+2 (MM), JJ published data at D+1.
_PUBLICATION_DELAY_DAYS = {
    (FAMILLE_INFORMATIVES, FREQUENCE_1M): 3,
    (FAMILLE_INFORMATIVES, FREQUENCE_MM): 2,
    (FAMILLE_PUBLIEES, FREQUENCE_JJ): 1,
}
#: A 6M meter publishes one block per semester: the monthly re-fetch must
#: span a whole block to yield complete months.
_SLIDING_MONTHS_6M = 12
#: Earliest year ``consommation_pdl`` accepts (``annee_min`` check).
_ANNEE_MIN = 2020

#: Definitive refusals of a PCE: recorded in ``pdl_sync_state``, never retried.
_REJECTIONS = (
    GrdfDroitAccesRequiredError,
    GrdfPceNotFoundError,
    GrdfDroitAccesNotFoundError,
)


# -- windows -----------------------------------------------------------------


def _ceil_month(value: date) -> date:
    """First day of ``value``'s month, or of the next one when ``value`` is
    not itself a first day: the first month fully after ``value``."""
    return value if value.day == 1 else months_back(value, -1)


def history_floor(
    today: date, famille: str, droit: GrdfDroitAcces | None = None
) -> date:
    """Oldest month start that can be asked for a data family.

    Bounded by ``sync_start_date``, by the history GRDF keeps (5 years for
    the published data, 3 for the informative ones: an older ``date_debut``
    is refused as a whole) and by the consumption perimeter of the access
    right, outside which GRDF serves nothing.
    """
    settings = get_grdf_adict_settings()
    floor = max(
        _ceil_month(settings.sync_start_date),
        _ceil_month(add_years(today, -_HISTORY_YEARS[famille])),
    )
    if droit is not None and droit.date_debut_perimetre_conso is not None:
        floor = max(floor, _ceil_month(droit.date_debut_perimetre_conso))
    return floor


def compute_backfill_window(
    today: date, famille: str, droit: GrdfDroitAcces | None = None
) -> tuple[date, date]:
    """Full-history window ``[debut, fin)`` of a data family, ending on the
    first day of the current month (last complete month included)."""
    return history_floor(today, famille, droit), first_of_current_month(today)


def compute_sliding_window(
    today: date, frequence: str | None, famille: str
) -> tuple[date, date]:
    """Re-fetch window ``[debut, fin)`` of the regular syncs.

    Ends on the last month GRDF has fully published, given the publication
    delay of the family for this reading frequency, and goes back
    ``sync_window_months`` months (a year for the 6M meters) so that later
    corrections reach the database.
    """
    delay = _PUBLICATION_DELAY_DAYS.get((famille, frequence), 0)
    fin = first_of_current_month(today - timedelta(days=delay))
    months = (
        _SLIDING_MONTHS_6M
        if frequence == FREQUENCE_6M
        else get_grdf_adict_settings().sync_window_months
    )
    return months_back(fin, months), fin


def resolve_window(
    today: date,
    famille: str,
    droit: GrdfDroitAcces | None,
    date_debut: date | None,
    date_fin: date | None,
) -> tuple[date, date] | None:
    """Requested window clamped to what GRDF can serve for the family;
    ``None`` when nothing is left. Missing bounds mean the full history."""
    floor, fin_max = compute_backfill_window(today, famille, droit)
    debut = max(date_debut, floor) if date_debut is not None else floor
    fin = min(date_fin, fin_max) if date_fin is not None else fin_max
    return (debut, fin) if debut < fin else None


# -- per-PDL sync ------------------------------------------------------------


def _serves_informatives(frequence: str | None) -> bool:
    """Whether GRDF serves informative data for this reading frequency (1M,
    MM, or a frequency not known yet)."""
    return frequence is None or frequence in FREQUENCES_INFORMATIVES


def familles_for(droit: GrdfDroitAcces, frequence: str | None) -> list[str]:
    """Data families to fetch, within the perimeter of the right: always
    every family the meter is served for, never a subset (see the module
    docstring)."""
    selected: list[str] = []
    if droit.a_perimetre_publiees is not False:
        selected.append(FAMILLE_PUBLIEES)
    if droit.a_perimetre_informatives is not False and _serves_informatives(frequence):
        selected.append(FAMILLE_INFORMATIVES)
    return selected


async def _fetch_famille(
    client: GrdfAdictClient,
    pce: str,
    famille: str,
    window: tuple[date, date],
) -> tuple[list[ReleveConso], bool]:
    """Rows of one family over a window, chunked newest-first, and whether
    GRDF's history depth cut the window short.

    The informative data of a PCE whose perimeter does not cover them are
    simply not served: no row, no error.
    """
    fetch = (
        client.consos_publiees
        if famille == FAMILLE_PUBLIEES
        else client.consos_informatives
    )
    chunk_months = get_grdf_adict_settings().sync_chunk_months
    rows: list[ReleveConso] = []
    for chunk_debut, chunk_fin in iter_chunks(*window, chunk_months):
        try:
            rows.extend(
                await fetch(
                    pce, PeriodeQuery(date_debut=chunk_debut, date_fin=chunk_fin)
                )
            )
        except GrdfHistoryDepthError:
            logger.info(
                "GRDF history depth reached for PCE %s (%s) at chunk %s..%s; "
                "keeping newer chunks",
                pce,
                famille,
                chunk_debut,
                chunk_fin,
            )
            return rows, True
        except GrdfDroitAccesRequiredError as exc:
            if famille == FAMILLE_INFORMATIVES and exc.code in HORS_PERIMETRE_CODES:
                logger.info(
                    "GRDF informative data of PCE %s not served: %s", pce, exc.code
                )
                return rows, False
            raise
    return rows, False


async def sync_pdl_readings(
    db: AsyncSession,
    client: GrdfAdictClient,
    pdl: PDLGazNaturel,
    date_debut: date | None = None,
    date_fin: date | None = None,
    *,
    backfill: bool = False,
    raise_rejections: bool = False,
) -> dict:
    """Fetch and persist the monthly consumptions of one gas PDL.

    Every family the meter is served for is fetched, then aggregated
    together. ``[date_debut, date_fin)`` is clamped per data family to what GRDF can
    serve (history depth, perimeter of the right, last complete month);
    missing bounds mean the full history. Every row of every chunk is
    collected first, then aggregated and merged once: a published block may
    straddle two chunks, and a month is only stored when complete.

    - history-depth rejection: expected on old chunks, the newer ones are kept;
    - access right refused, expired or revoked, unknown PCE: definitive for
      this PDL, recorded in ``pdl_sync_state`` and returned as ``rejected``
      (raised instead when ``raise_rejections``, for the on-demand fetch);
    - transient errors (timeout, 5xx, 429, ``2000100``): recorded then
      re-raised so the Procrastinate retry strategy takes over.

    A successful run with ``backfill=True`` marks the PDL's full history as
    ingested (``backfill_completed_at``).
    """
    droit = await grdf_droit_acces_service.get_active_droit(db, pdl.id)
    if droit is None:
        return {"status": "skipped_no_active_right"}

    today = date.today()
    frequence = pdl.frequence_releve
    windows = {
        famille: window
        for famille in familles_for(droit, frequence)
        if (window := resolve_window(today, famille, droit, date_debut, date_fin))
    }
    if not windows:
        return {"status": "skipped_empty_window"}
    overall = (
        min(window[0] for window in windows.values()),
        max(window[1] for window in windows.values()),
    )

    rows: dict[str, list[ReleveConso]] = {famille: [] for famille in FAMILLES}
    history_clamped = False
    try:
        for famille, window in windows.items():
            rows[famille], clamped = await _fetch_famille(
                client, pdl.pdl_identifier, famille, window
            )
            history_clamped = history_clamped or clamped
    except _REJECTIONS as exc:
        await upsert_sync_state(
            db,
            pdl.id,
            window=overall,
            success=False,
            error=exc.message,
            sge_code=exc.code,
            provider=PROVIDER,
        )
        logger.warning(
            "GRDF rejected PCE %s (%s): %s", pdl.pdl_identifier, exc.code, exc.message
        )
        if raise_rejections:
            raise
        return {"status": "rejected", "code": exc.code, **UpsertAPIResult().__dict__}
    except Exception as exc:
        await upsert_sync_state(
            db,
            pdl.id,
            window=overall,
            success=False,
            error=exc.message if isinstance(exc, GrdfError) else str(exc),
            sge_code=exc.code if isinstance(exc, GrdfError) else None,
            provider=PROVIDER,
        )
        raise

    releves = [
        releve
        for releve in releves_to_mensuel(
            rows[FAMILLE_INFORMATIVES], rows[FAMILLE_PUBLIEES], frequence
        )
        if releve.annee >= _ANNEE_MIN
    ]
    result = await upsert_from_api(
        db, pdl.id, releves, provider=PROVIDER, system_actor=SYSTEM_ACTOR_GRDF
    )
    await upsert_sync_state(
        db, pdl.id, window=overall, success=True, provider=PROVIDER, backfill=backfill
    )
    return {
        "status": "history_clamped" if history_clamped else "success",
        **result.__dict__,
    }


# -- selections --------------------------------------------------------------


def _active_droit_pdls_stmt():
    """Gas PDLs counted in kWh holding a usable access right (``active``,
    under an active consent), every OP. GRDF readings are kWh, stored as is:
    a PDL counted in m3 is never synchronized."""
    return (
        select(PDLGazNaturel.id, PDLGazNaturel.op_id, PDLGazNaturel.frequence_releve)
        .join(GrdfDroitAcces, GrdfDroitAcces.pdl_id == PDLGazNaturel.id)
        .where(
            *grdf_droit_acces_service.active_droit_conditions(),
            PDLGazNaturel.unit == EnergyStorageUnitEnum.kwh.value,
        )
        .order_by(PDLGazNaturel.op_id, PDLGazNaturel.id)
    )


def _pending_backfill_pdls_stmt(op_id: str | None = None):
    """Gas PDLs holding an ``active`` access right whose full history was
    never successfully backfilled (no sync-state row, or marker not set)."""
    stmt = (
        _active_droit_pdls_stmt()
        .outerjoin(
            PDLSyncState,
            and_(
                PDLSyncState.pdl_id == PDLGazNaturel.id,
                PDLSyncState.provider == PROVIDER.value,
            ),
        )
        .where(PDLSyncState.backfill_completed_at.is_(None))
    )
    if op_id is not None:
        stmt = stmt.where(PDLGazNaturel.op_id == op_id)
    return stmt


async def list_sync_pdls(
    db: AsyncSession, frequences: frozenset[str | None], *, op_id: str | None = None
) -> list[tuple[UUID, str | None]]:
    """``(pdl_id, frequence)`` of the PDLs holding an ``active`` right whose
    reading frequency is one of ``frequences`` (``None``: not known yet)."""
    stmt = _active_droit_pdls_stmt()
    if op_id is not None:
        stmt = stmt.where(PDLGazNaturel.op_id == op_id)
    return [
        (pdl_id, frequence)
        for pdl_id, _op_id, frequence in (await db.execute(stmt)).all()
        if frequence in frequences
    ]


# -- defer helpers (never raise) ---------------------------------------------


async def defer_pdl_backfill(pdl_id: UUID, *, schedule_in_seconds: int = 0) -> bool:
    """Enqueue the full-history collection of one PDL (right activation,
    backfill sweep). True when a job was newly deferred."""
    from app.worker.tasks.grdf_sync import grdf_backfill_pdl

    return await grdf_droit_acces_service._defer(
        grdf_backfill_pdl,
        lock=f"grdf-backfill-pdl-{pdl_id}",
        label=f"consumption backfill of PDL {pdl_id}",
        schedule_in_seconds=schedule_in_seconds,
        execution_lock=fetch_consommations_lock(pdl_id),
        pdl_id=str(pdl_id),
    )


async def defer_pdl_sync(
    pdl_id: UUID,
    date_debut: date,
    date_fin: date,
    *,
    schedule_in_seconds: int = 0,
) -> bool:
    """Enqueue the sync of one PDL over a window, every data family the
    meter is served for.

    The queueing lock is per job type; the execution lock is the one of the
    on-demand fetch, shared with the backfill: the jobs of a PDL run one at
    a time (their upserts are a SELECT followed by an INSERT)."""
    from app.worker.tasks.grdf_sync import grdf_sync_pdl

    return await grdf_droit_acces_service._defer(
        grdf_sync_pdl,
        lock=f"grdf-sync-pdl-{pdl_id}",
        label=f"consumption sync of PDL {pdl_id}",
        schedule_in_seconds=schedule_in_seconds,
        execution_lock=fetch_consommations_lock(pdl_id),
        pdl_id=str(pdl_id),
        date_debut=date_debut.isoformat(),
        date_fin=date_fin.isoformat(),
    )


async def defer_op_backfill(op_id: str) -> bool:
    """Enqueue the full-history collection of every PDL of an OP."""
    from app.worker.tasks.grdf_sync import grdf_sync_op

    return await grdf_droit_acces_service._defer(
        grdf_sync_op,
        lock=f"grdf-backfill-op-{op_id}",
        label=f"consumption backfill of OP {op_id}",
        op_id=op_id,
        backfill=True,
    )


# -- sweeps ------------------------------------------------------------------


async def backfill_pdls(db: AsyncSession, op_id: str | None = None) -> dict:
    """Defer the backfill of every not-yet-backfilled PDL holding an
    ``active`` right (of one OP, or of all), spaced to smooth the ADICT
    calls. Repeated sweeps converge to a no-op."""
    rows = (await db.execute(_pending_backfill_pdls_stmt(op_id))).all()
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    deferred = 0
    for index, (pdl_id, _op_id, _frequence) in enumerate(rows):
        if await defer_pdl_backfill(pdl_id, schedule_in_seconds=index * spacing):
            deferred += 1
    total_ops = len({row_op_id for _, row_op_id, _ in rows})
    return {"total_ops": total_ops, "total_pdls": len(rows), "deferred": deferred}


async def backfill_all_grdf_ops(session: AsyncSession) -> dict:
    """Backfill sweep behind the ``backfill_grdf_consents`` admin task."""
    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF backfill sweep skipped: sync disabled")
        return {"total_ops": 0, "total_pdls": 0, "deferred": 0}
    result = await backfill_pdls(session)
    logger.info("GRDF consumption backfill sweep: %s", result)
    return result


def _sliding_envelope(today: date, frequence: str | None) -> tuple[date, date]:
    """Window ``[debut, fin)`` spanning the sliding windows of every family
    the frequency is served for. The publication delays differ per family:
    each one is clamped again at execution time, and a month a family does
    not cover yet is simply not emitted from it."""
    familles = [FAMILLE_PUBLIEES]
    if _serves_informatives(frequence):
        familles.append(FAMILLE_INFORMATIVES)
    windows = [
        compute_sliding_window(today, frequence, famille) for famille in familles
    ]
    return min(debut for debut, _ in windows), max(fin for _, fin in windows)


async def _fan_out(
    db: AsyncSession,
    frequences: frozenset[str | None],
    *,
    op_id: str | None = None,
) -> dict:
    """Defer the sliding-window sync of the PDLs of the given frequencies,
    spaced to smooth the ADICT calls."""
    today = date.today()
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    pdls = await list_sync_pdls(db, frequences, op_id=op_id)
    deferred = 0
    for index, (pdl_id, frequence) in enumerate(pdls):
        date_debut, date_fin = _sliding_envelope(today, frequence)
        if await defer_pdl_sync(
            pdl_id, date_debut, date_fin, schedule_in_seconds=index * spacing
        ):
            deferred += 1
    return {"status": "fanned_out", "total": len(pdls), "deferred": deferred}


_FREQUENCES_MONTHLY = frozenset({FREQUENCE_6M})
_FREQUENCES_DAILY = frozenset({FREQUENCE_1M, FREQUENCE_MM, FREQUENCE_JJ, None})


async def sync_publiees_monthly(db: AsyncSession) -> dict:
    """Monthly sweep: published data of the 6M meters."""
    return await _fan_out(db, _FREQUENCES_MONTHLY)


async def sync_informatives_daily(db: AsyncSession) -> dict:
    """Daily sweep: published and informative data, together, of the 1M and
    MM meters and of the meters whose frequency is not known yet; published
    data of the JJ meters (published every day)."""
    return await _fan_out(db, _FREQUENCES_DAILY)


async def sync_op(db: AsyncSession, op_id: str) -> dict:
    """Sliding-window sync of every gas PDL of one OP, whatever its reading
    frequency."""
    return await _fan_out(db, _FREQUENCES_MONTHLY | _FREQUENCES_DAILY, op_id=op_id)


async def sync_droits_admin(session: AsyncSession) -> dict:
    """Mirror GRDF's access rights now (``sync_grdf_droits`` admin task):
    same run as the daily task, without waiting for it."""
    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF access rights sync skipped: sync disabled")
        return {"status": "skipped_sync_disabled"}
    async with get_grdf_adict_client() as client:
        return await grdf_droit_acces_service.sync_droits_acces(session, client)
