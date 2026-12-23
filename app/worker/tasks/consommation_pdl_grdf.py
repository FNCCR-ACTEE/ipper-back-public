"""GRDF consumption-retrieval Procrastinate task.

Executes the ingestion deferred by ``POST /pdls/{pdl_id}/fetch-consommations``
on a gas PDL (see
``app.services.consommation_pdl_grdf.enqueue_fetch_consommations_grdf``).

Retry policy (``app.worker.retry.grdf_retry_strategy``): only transient ADICT
failures are retried. Definitive GRDF refusals (access right, unknown PCE,
invalid period) fail the job permanently, the polling endpoint then reports
``failed``.

Validity is re-checked at execution time: a PDL deleted or reclassified
between defer and run is a silent no-op, and a job left in the queue when
``GRDF_ADICT_SYNC_ENABLED`` is turned off never reaches GRDF.
"""

from datetime import date
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectin_polymorphic

from app.core.settings import get_grdf_adict_settings
from app.integrations.grdf.factory import get_grdf_adict_client
from app.models.pdl import PDL, PDLGazNaturel
from app.services import consommation_pdl_grdf as consommation_pdl_grdf_service
from app.worker.app import procrastinate_app
from app.worker.retry import grdf_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

GRDF_QUEUE = "grdf"


@procrastinate_app.task(
    name=consommation_pdl_grdf_service.FETCH_CONSOMMATIONS_GRDF_TASK_NAME,
    queue=GRDF_QUEUE,
    retry=grdf_retry_strategy(),
)
async def fetch_consommations_grdf(
    *,
    pdl_id: str,
    date_debut: str | None = None,
    date_fin: str | None = None,
) -> dict:
    """Fetch the monthly GRDF consumptions of one gas PDL and merge them.

    Args are JSON-serializable: ``pdl_id`` is a UUID string, dates are ISO
    strings (the original user request, bounds are recomputed here).
    """
    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF consumption fetch skipped for PDL %s: sync disabled", pdl_id)
        return {"pdl_id": pdl_id, "status": "skipped_sync_disabled"}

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
                "GRDF consumption fetch skipped: PDL %s is missing or not natural gas",
                pdl_id,
            )
            return {"pdl_id": pdl_id, "status": "skipped_not_gaz_naturel"}
        async with get_grdf_adict_client() as client:
            summary = (
                await consommation_pdl_grdf_service.fetch_and_upsert_consommations_grdf(
                    session,
                    client,
                    pdl,
                    date_debut=date.fromisoformat(date_debut) if date_debut else None,
                    date_fin=date.fromisoformat(date_fin) if date_fin else None,
                )
            )

    return {"pdl_id": pdl_id, **summary}
