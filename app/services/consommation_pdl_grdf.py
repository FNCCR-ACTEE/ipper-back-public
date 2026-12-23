"""GRDF monthly-consumption retrieval for one gas PDL, on demand.

Gas twin of ``app.services.consommation_pdl_enedis``, behind the same
``/pdls/{pdl_id}/fetch-consommations`` endpoints:
``enqueue_fetch_consommations_grdf`` runs the synchronous validations (gas
PDL, active access right, date bounds) and defers the ingestion to the
Procrastinate worker (``app.worker.tasks.consommation_pdl_grdf``), which
calls ``fetch_and_upsert_consommations_grdf``.

The ingestion itself is the one of the regular syncs
(``app.services.grdf_sync.sync_pdl_readings``): API fields only, manual
entries never touched, audited, traced in ``pdl_sync_state``, idempotent.
"""

from datetime import date, timedelta
import logging

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_grdf_adict_settings
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.consommation_pdl import ConsommationFetchEnCoursError
from app.exceptions.grdf import (
    GrdfDroitAccesRequiredError,
    GrdfInvalidPeriodError,
    GrdfSyncDisabledError,
    PDLGrdfUniteNonKwhError,
    PDLNotGazNaturelError,
)
from app.integrations.grdf.client import GrdfAdictClient
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDL, PDLGazNaturel
from app.schemas.consommation_pdl_enedis import (
    FetchConsommationsJobResponse,
    FetchConsommationsQueuedResponse,
)
from app.services import (
    consommation_pdl_enedis as consommation_pdl_enedis_service,
    grdf_droit_acces as grdf_droit_acces_service,
    grdf_sync as grdf_sync_service,
    worker_job as worker_job_service,
)
from app.services.enedis_sync import months_back
from app.worker.app import procrastinate_app


logger = logging.getLogger(__name__)

# Name of the Procrastinate task executing the retrieval. The task decorator
# in ``app.worker.tasks.consommation_pdl_grdf`` registers under this exact
# name; deferring by name (``configure_task``) avoids importing the task
# module, which imports this service for its execution core.
FETCH_CONSOMMATIONS_GRDF_TASK_NAME = (
    "app.worker.tasks.consommation_pdl_grdf.fetch_consommations_grdf"
)


#: Above the default priority (0) of the background syncs.
ON_DEMAND_PRIORITY = 1


def _validate_pdl_gaz(pdl: PDL) -> None:
    if pdl.energy_class != PDLClassEnum.gaz_naturel:
        raise PDLNotGazNaturelError(pdl.id, pdl.energy_class)
    if pdl.unit != EnergyStorageUnitEnum.kwh.value:
        raise PDLGrdfUniteNonKwhError(pdl.id, pdl.unit)


async def _require_active_droit(db: AsyncSession, pdl: PDL) -> GrdfDroitAcces:
    droit = await grdf_droit_acces_service.get_active_droit(db, pdl.id)
    if droit is None:
        raise GrdfDroitAccesRequiredError(
            pce=pdl.pdl_identifier,
            message="aucun droit d'accès GRDF actif sur ce PCE",
        )
    return droit


def _compute_bounds(
    droit: GrdfDroitAcces,
    date_debut: date | None,
    date_fin: date | None,
    today: date | None = None,
) -> tuple[date, date, list[str]]:
    """Resolve the effective retrieval range ``[debut, fin_exclusive)``.

    Whole months only, capped at the last completed month and floored to
    what GRDF serves for the published data (5 years of history, perimeter
    of the access right). Truncations are reported as warnings.
    """
    today = today or date.today()
    warnings: list[str] = []
    floor, fin_max = grdf_sync_service.compute_backfill_window(
        today, grdf_sync_service.FAMILLE_PUBLIEES, droit
    )

    if date_fin is None:
        fin_exclusive = fin_max
    else:
        requested = months_back(date_fin.replace(day=1), -1)
        fin_exclusive = min(requested, fin_max)
        if fin_exclusive < requested:
            last_month = fin_exclusive - timedelta(days=1)
            warnings.append(
                f"dateFin tronquée au dernier mois révolu "
                f"({last_month.month:02d}/{last_month.year})."
            )

    debut = (date_debut or floor).replace(day=1)
    if debut < floor:
        debut = floor
        warnings.append(
            f"dateDebut tronquée au {floor.isoformat()} (profondeur d'historique "
            "GRDF et périmètre du droit d'accès)."
        )

    if debut >= fin_exclusive:
        raise GrdfInvalidPeriodError(
            f"la plage demandée est vide : début effectif {debut}, "
            f"fin effective {fin_exclusive - timedelta(days=1)}."
        )
    return debut, fin_exclusive, warnings


async def enqueue_fetch_consommations_grdf(
    db: AsyncSession,
    pdl: PDL,
    date_debut: date | None = None,
    date_fin: date | None = None,
) -> FetchConsommationsQueuedResponse:
    """Validate the request and defer the retrieval to the worker (202).

    No GRDF call, no write. The requested dates (not the resolved bounds)
    are passed to the job: the worker recomputes them at execution time.

    Raises:
        GrdfSyncDisabledError: The global GRDF kill switch is off (503).
        PDLNotGazNaturelError: The PDL is not a natural gas PDL (400).
        PDLGrdfUniteNonKwhError: The gas PDL is not counted in kWh (400).
        GrdfDroitAccesRequiredError: No active access right on the PCE (403).
        GrdfInvalidPeriodError: Empty or inconsistent range (422).
        ConsommationFetchEnCoursError: A retrieval job is already queued or
            running for this PDL (409).
    """
    if not get_grdf_adict_settings().sync_enabled:
        raise GrdfSyncDisabledError()

    _validate_pdl_gaz(pdl)
    droit = await _require_active_droit(db, pdl)
    debut, fin_exclusive, warnings = _compute_bounds(droit, date_debut, date_fin)

    lock = consommation_pdl_enedis_service.fetch_consommations_lock(pdl.id)

    # The queueing lock only dedupes jobs waiting in the queue; reject
    # explicitly while a job runs (same reasoning as the Enedis twin).
    # The execution lock is shared with the background syncs of the PDL
    # (backfill, sweeps): Procrastinate runs the jobs of a lock in order,
    # even past a job scheduled for later, unless a higher priority is set.
    # The user's request must not wait behind a spaced sweep job.
    if await worker_job_service.has_running_job(lock):
        raise ConsommationFetchEnCoursError(pdl_id=pdl.id)

    try:
        job_id = await procrastinate_app.configure_task(
            FETCH_CONSOMMATIONS_GRDF_TASK_NAME,
            queueing_lock=lock,
            lock=lock,
            priority=ON_DEMAND_PRIORITY,
        ).defer_async(
            pdl_id=str(pdl.id),
            date_debut=date_debut.isoformat() if date_debut else None,
            date_fin=date_fin.isoformat() if date_fin else None,
        )
    except AlreadyEnqueued as exc:
        raise ConsommationFetchEnCoursError(pdl_id=pdl.id) from exc

    logger.info(
        "GRDF consumption fetch queued for PDL %s: job %s, range %s -> %s",
        pdl.pdl_identifier,
        job_id,
        debut,
        fin_exclusive,
    )
    return FetchConsommationsQueuedResponse(
        job_id=job_id,
        status=WorkerJobStatusEnum.queued,
        date_debut_effective=debut,
        date_fin_effective=fin_exclusive - timedelta(days=1),
        avertissements=warnings,
    )


async def get_fetch_consommations_job(
    pdl: PDL, job_id: int
) -> FetchConsommationsJobResponse:
    """Status of a GRDF retrieval job, scoped to the given PDL (404 for a
    job that does not exist, belongs to another task or to another PDL)."""
    return await consommation_pdl_enedis_service.get_fetch_consommations_job(
        pdl, job_id, task_name=FETCH_CONSOMMATIONS_GRDF_TASK_NAME
    )


async def fetch_and_upsert_consommations_grdf(
    db: AsyncSession,
    client: GrdfAdictClient,
    pdl: PDLGazNaturel,
    date_debut: date | None = None,
    date_fin: date | None = None,
) -> dict:
    """Execution core: fetch the GRDF consumptions of the range and merge them.

    Runs in the worker. The access right and the bounds are re-checked at
    execution time (they may have changed since the defer). A definitive
    GRDF refusal is recorded in ``pdl_sync_state`` and raised: the job fails
    and the polling endpoint reports ``failed``.

    Raises:
        GrdfDroitAccesRequiredError: Right no longer active, or refused by GRDF.
        GrdfInvalidPeriodError: Empty or inconsistent range.
        GrdfError: Other ADICT errors; only the transient ones are retried.
    """
    droit = await _require_active_droit(db, pdl)
    debut, fin_exclusive, warnings = _compute_bounds(droit, date_debut, date_fin)
    result = await grdf_sync_service.sync_pdl_readings(
        db, client, pdl, debut, fin_exclusive, raise_rejections=True
    )
    return {
        **result,
        "date_debut_effective": debut.isoformat(),
        "date_fin_effective": (fin_exclusive - timedelta(days=1)).isoformat(),
        "avertissements": warnings,
    }
