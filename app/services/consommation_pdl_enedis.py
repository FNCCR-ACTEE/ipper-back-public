"""Enedis monthly-consumption retrieval for one PDL.

The retrieval is asynchronous: ``enqueue_fetch_consommations_enedis`` runs
the synchronous validations (electricity PDL, active consent, date bounds)
and defers the actual ingestion to the Procrastinate worker
(``app.worker.tasks.consommation_pdl_enedis``), which calls
``fetch_and_upsert_consommations_enedis`` — SGE call then bulk
``INSERT ... ON CONFLICT (pdl_id, annee, mois) DO UPDATE`` writing only the
API fields (``consommation_api``, ``api_provider``, ``api_updated_at``,
``api_nature``). Manual entries (``consommation``/``cout``) and source
selections are never touched, and re-running is idempotent.

Job deduplication relies on Procrastinate locks (one queued and one running
job per PDL at most); job status is read back through
``get_fetch_consommations_job`` for the polling endpoint.
"""

from datetime import UTC, date, datetime, timedelta
import logging
from uuid import UUID

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_enedis_sge_settings
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.consommation_pdl import (
    ConsommationFetchEnCoursError,
    ConsommationFetchJobNotFoundError,
)
from app.exceptions.enedis import (
    ENEDIS_INDEX_FALLBACK_TRIGGERS,
    EnedisConsentRequiredError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeMeasureUnavailableError,
    EnedisSyncDisabledError,
    PDLNotElectriciteError,
)
from app.integrations.enedis.index_service import consulter_index_mensuels
from app.integrations.enedis.mesures_service import (
    HISTORY_DEPTH_MONTHS,
    MesureMensuelle,
    _add_months,
    consulter_mesures_mensuelles,
    history_floor,
)
from app.models.consommation_pdl import ConsommationPDL
from app.models.pdl import PDL
from app.schemas.consommation_pdl_enedis import (
    FetchConsommationsEnedisJobResponse,
    FetchConsommationsEnedisQueuedResponse,
    FetchConsommationsEnedisResponse,
)
from app.services import (
    consentement as consentement_service,
    worker_job as worker_job_service,
)
from app.services.site_climat import queue_pdl_sites_climat_refresh
from app.worker.app import procrastinate_app


logger = logging.getLogger(__name__)

# Name of the Procrastinate task executing the retrieval. The task decorator
# in ``app.worker.tasks.consommation_pdl_enedis`` registers under this exact
# name; deferring by name (``configure_task``) avoids importing the task
# module, which imports this service for its execution core.
FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME = (
    "app.worker.tasks.consommation_pdl_enedis.fetch_consommations_enedis"
)

# Valid values for consommation_pdl.api_nature (String(1)): 'B' réel,
# 'E' estimé. Anything else from SGE is stored as NULL.
_KNOWN_NATURES = {"B", "E"}


def fetch_consommations_lock(pdl_id: UUID | str) -> str:
    """Procrastinate lock key: one fetch queued and one running per PDL."""
    return f"fetch-consommations-pdl-{pdl_id}"


def _compute_bounds(
    date_debut: date | None,
    date_fin: date | None,
    today: date | None = None,
) -> tuple[date, date, list[str]]:
    """Resolve the effective retrieval range ``[debut, fin_exclusive)``.

    ``fin_exclusive`` is the first day of the month after the last month to
    retrieve (matching the exclusive ``date_fin`` of
    ``consulter_mesures_mensuelles``), capped at the current month's first
    day so only completed months are requested — same rule as
    ``validate_mois_saisie``. ``debut`` is floored to ``history_floor``:
    SGE rejects as a whole any window starting before
    ``today - HISTORY_DEPTH_MONTHS``. Truncations are reported as warnings.
    """
    today = today or date.today()
    warnings: list[str] = []
    current_month_start = today.replace(day=1)

    if date_fin is None:
        fin_exclusive = current_month_start
    else:
        requested_fin_exclusive = _add_months(date_fin.replace(day=1), 1)
        fin_exclusive = min(requested_fin_exclusive, current_month_start)
        if fin_exclusive < requested_fin_exclusive:
            last_month = fin_exclusive - timedelta(days=1)
            warnings.append(
                f"dateFin tronquée au dernier mois révolu "
                f"({last_month.month:02d}/{last_month.year})."
            )

    floor = history_floor(today)
    debut = (date_debut or floor).replace(day=1)
    if debut < floor:
        debut = floor
        warnings.append(
            f"dateDebut tronquée au {floor.isoformat()} (profondeur "
            f"d'historique Enedis limitée à {HISTORY_DEPTH_MONTHS} mois)."
        )

    if debut >= fin_exclusive:
        raise EnedisSgeInvalidPeriodError(
            f"la plage demandée est vide : début effectif {debut}, "
            f"fin effective {fin_exclusive - timedelta(days=1)}."
        )

    return debut, fin_exclusive, warnings


def _filter_mesures(
    mesures: list[MesureMensuelle], warnings: list[str]
) -> list[MesureMensuelle]:
    """Drop measures that cannot be persisted.

    Same value-domain rule as the Enedis sweep (``_keep_releve``): the
    ``consommation_api_positive`` check accepts zero (unoccupied building,
    disconnected meter) and only rejects negative readings.
    """
    kept = [m for m in mesures if m.valeur_kwh >= 0]
    skipped = [m for m in mesures if m.valeur_kwh < 0]
    if skipped:
        months = ", ".join(f"{m.mois:02d}/{m.annee}" for m in skipped)
        warnings.append(f"Mesures ignorées (valeur négative) : {months}.")
    return kept


#: Warnings surfaced to the caller when the INDEX fallback is involved.
WARNING_INDEX_FALLBACK = (
    "Mesures dérivées des index du compteur (télérelève C1-C4) : les mois "
    "répartis entre deux relevés sont marqués estimés (E)."
)


async def _consulter_mesures_avec_fallback(
    pdl_identifier: str,
    debut: date,
    fin_exclusive: date,
    warnings: list[str],
) -> list[MesureMensuelle]:
    """ENERGIE monthly measures, falling back on INDEX readings for C1-C4.

    Mirrors the worker sync trigger (``app.services.enedis_sync``): a "no
    measure of this type" answer or an empty ENERGIE response switches to
    the cumulative index readings when the fallback is enabled. The on-demand
    path always probes ENERGIE first (no per-PDL memory here).
    """
    settings = get_enedis_sge_settings()
    try:
        mesures = await consulter_mesures_mensuelles(
            pdl_identifier,
            debut,
            fin_exclusive,
            cadre_acces="ACCORD_CLIENT",
            corrigees=False,
        )
    except ENEDIS_INDEX_FALLBACK_TRIGGERS as exc:
        if not settings.index_fallback_enabled:
            raise
        trigger = exc.code or "requête ENERGIE refusée"
    else:
        if (
            mesures
            or not settings.index_fallback_enabled
            or not settings.index_fallback_on_empty
        ):
            return mesures
        trigger = "réponse ENERGIE vide"

    logger.info(
        "Enedis on-demand fetch PDL %s: ENERGIE unavailable (%s), trying INDEX",
        pdl_identifier,
        trigger,
    )
    try:
        mesures = await consulter_index_mensuels(pdl_identifier, debut, fin_exclusive)
    except EnedisSgeMeasureUnavailableError:
        mesures = []
    if mesures:
        warnings.append(WARNING_INDEX_FALLBACK)
        return mesures
    warnings.append(
        f"Aucune mesure ENERGIE ni INDEX disponible sur ce point ({trigger})."
    )
    return []


def _build_rows(
    pdl_id: UUID, mesures: list[MesureMensuelle], now: datetime
) -> list[dict]:
    """Insert values for the upsert: API fields only, nature normalized."""
    return [
        {
            "pdl_id": pdl_id,
            "annee": m.annee,
            "mois": m.mois,
            "consommation_api": m.valeur_kwh,
            "api_provider": ConsentementProviderEnum.enedis.value,
            "api_updated_at": now,
            "api_nature": m.nature if m.nature in _KNOWN_NATURES else None,
        }
        for m in mesures
    ]


def _validate_pdl_electricite(pdl: PDL) -> None:
    if pdl.energy_class != PDLClassEnum.electricite:
        raise PDLNotElectriciteError(pdl_id=pdl.id, energy_class=pdl.energy_class)


async def _require_active_consent(db: AsyncSession, pdl: PDL) -> None:
    consent = await consentement_service.get_active_consentement_by_op_id(
        db=db, op_id=pdl.op_id, provider=ConsentementProviderEnum.enedis
    )
    if consent is None:
        raise EnedisConsentRequiredError(pdl.op_id)


async def enqueue_fetch_consommations_enedis(
    db: AsyncSession,
    pdl: PDL,
    date_debut: date | None = None,
    date_fin: date | None = None,
) -> FetchConsommationsEnedisQueuedResponse:
    """Validate the request and defer the retrieval to the worker (202).

    Synchronous steps: electricity-PDL validation, active-consent check and
    date-bound resolution — no SGE call, no write. The original requested
    dates (not the resolved bounds) are passed to the job so the worker
    recomputes the "last completed month" cap at execution time.

    Raises:
        EnedisSyncDisabledError: The global Enedis kill switch is off (503).
        PDLNotElectriciteError: The PDL is not an electricity PDL (400).
        EnedisConsentRequiredError: No active Enedis consent for the OP (403).
        EnedisSgeInvalidPeriodError: Empty or inconsistent range (422).
        ConsommationFetchEnCoursError: A retrieval job is already queued or
            running for this PDL (409).
    """
    if not get_enedis_sge_settings().sync_enabled:
        raise EnedisSyncDisabledError()

    _validate_pdl_electricite(pdl)
    await _require_active_consent(db, pdl)
    debut, fin_exclusive, warnings = _compute_bounds(date_debut, date_fin)

    lock = fetch_consommations_lock(pdl.id)

    # The queueing lock only dedupes jobs waiting in the queue (partial
    # unique index on status='todo'); reject explicitly while a job runs.
    # The residual race is harmless: `lock` serializes execution and the
    # upsert is idempotent.
    if await worker_job_service.has_running_job(lock):
        raise ConsommationFetchEnCoursError(pdl_id=pdl.id)

    try:
        job_id = await procrastinate_app.configure_task(
            FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME,
            queueing_lock=lock,
            lock=lock,
        ).defer_async(
            pdl_id=str(pdl.id),
            date_debut=date_debut.isoformat() if date_debut else None,
            date_fin=date_fin.isoformat() if date_fin else None,
        )
    except AlreadyEnqueued as exc:
        raise ConsommationFetchEnCoursError(pdl_id=pdl.id) from exc

    logger.info(
        "Enedis consumption fetch queued for PDL %s: job %s, range %s -> %s",
        pdl.pdl_identifier,
        job_id,
        debut,
        fin_exclusive,
    )
    return FetchConsommationsEnedisQueuedResponse(
        job_id=job_id,
        status=WorkerJobStatusEnum.queued,
        date_debut_effective=debut,
        date_fin_effective=fin_exclusive - timedelta(days=1),
        avertissements=warnings,
    )


async def get_fetch_consommations_job(
    pdl: PDL,
    job_id: int,
    *,
    task_name: str = FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME,
) -> FetchConsommationsEnedisJobResponse:
    """Return the status of a retrieval job, scoped to the given PDL.

    A job id that does not exist, belongs to another task, or targets
    another PDL yields a 404 — job ids are not guessable across PDLs.
    ``task_name`` is the retrieval task of the PDL's distributor (Enedis by
    default, GRDF for a gas PDL).
    """
    job = await worker_job_service.get_job(job_id)
    if (
        job is None
        or job.task_name != task_name
        or job.task_kwargs.get("pdl_id") != str(pdl.id)
    ):
        raise ConsommationFetchJobNotFoundError(job_id=job_id, pdl_id=pdl.id)

    return FetchConsommationsEnedisJobResponse(
        job_id=job_id, status=worker_job_service.map_job_status(job.status)
    )


async def fetch_and_upsert_consommations_enedis(
    db: AsyncSession,
    pdl: PDL,
    date_debut: date | None = None,
    date_fin: date | None = None,
) -> FetchConsommationsEnedisResponse:
    """Execution core: fetch monthly Enedis consumptions and upsert them.

    Runs in the worker. Re-checks the active consent and the date bounds at
    execution time (they may have changed between defer and run), then calls
    SGE (données brutes) and bulk-upserts on ``(pdl_id, annee, mois)``
    touching only the API fields.

    Raises:
        EnedisConsentRequiredError: Consent revoked since the defer (403 /
            permanent job failure).
        EnedisSgeInvalidPeriodError: Empty or inconsistent range (422).
        EnedisSge*Error: SGE errors from the wrapper; only timeout/transport
            errors are retried by the task's retry strategy.
    """
    await _require_active_consent(db, pdl)

    debut, fin_exclusive, warnings = _compute_bounds(date_debut, date_fin)

    mesures = await _consulter_mesures_avec_fallback(
        pdl.pdl_identifier, debut, fin_exclusive, warnings
    )

    kept = _filter_mesures(mesures, warnings)
    if not kept:
        warnings.append("Aucune mesure exploitable retournée par Enedis.")
        return FetchConsommationsEnedisResponse(
            mois_recuperes=0,
            mois_crees=0,
            mois_mis_a_jour=0,
            date_debut_effective=debut,
            date_fin_effective=fin_exclusive - timedelta(days=1),
            avertissements=warnings,
        )

    keys = [(m.annee, m.mois) for m in kept]
    existing = {
        tuple(row)
        for row in (
            await db.execute(
                select(ConsommationPDL.annee, ConsommationPDL.mois).where(
                    ConsommationPDL.pdl_id == pdl.id,
                    tuple_(ConsommationPDL.annee, ConsommationPDL.mois).in_(keys),
                )
            )
        ).all()
    }

    now = datetime.now(UTC)
    rows = _build_rows(pdl.id, kept, now)
    stmt = insert(ConsommationPDL).values(rows)
    # Only the API fields (+ updated_at, whose onupdate does not fire in the
    # ON CONFLICT path) are updated: manual entries and source selections
    # are preserved by construction.
    stmt = stmt.on_conflict_do_update(
        constraint="uq_consommation_pdl_pdl_id_annee_mois",
        set_={
            "consommation_api": stmt.excluded.consommation_api,
            "api_provider": stmt.excluded.api_provider,
            "api_updated_at": stmt.excluded.api_updated_at,
            "api_nature": stmt.excluded.api_nature,
            "updated_at": func.now(),
        },
    )
    await db.execute(stmt)
    await db.commit()
    if any(key not in existing for key in keys):
        await queue_pdl_sites_climat_refresh(db, pdl.id)

    mois_mis_a_jour = sum(1 for key in keys if key in existing)
    logger.info(
        "Enedis consumptions upserted for PDL %s: %s months (%s created, "
        "%s updated), range %s -> %s",
        pdl.pdl_identifier,
        len(kept),
        len(kept) - mois_mis_a_jour,
        mois_mis_a_jour,
        debut,
        fin_exclusive,
    )
    return FetchConsommationsEnedisResponse(
        mois_recuperes=len(kept),
        mois_crees=len(kept) - mois_mis_a_jour,
        mois_mis_a_jour=mois_mis_a_jour,
        date_debut_effective=debut,
        date_fin_effective=fin_exclusive - timedelta(days=1),
        avertissements=warnings,
    )
