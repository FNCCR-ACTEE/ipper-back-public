"""Enedis consumption-retrieval Procrastinate task.

Executes the ingestion deferred by ``POST /pdl/{pdl_id}/fetch-consommations``
(see ``app.services.consommation_pdl_enedis.enqueue_fetch_consommations_enedis``):
SGE call then idempotent upsert of the ``consommation_pdl`` API fields.

Retry policy (``app.worker.retry.enedis_retry_strategy``): only transient
SGE failures (timeout, transport/protocol errors) are retried, with
exponential backoff. Functional SGE errors
(consent refused, unknown point, history depth, invalid period) and a
revoked IPPER consent fail the job permanently — the polling endpoint then
reports ``failed``.

Validity is re-checked at execution time, not at defer time: a PDL deleted
or reclassified between defer and run is a silent no-op. The global kill
switch ``ENEDIS_SGE_SYNC_ENABLED`` is read the same way, so a job left in
the queue when the collection is suspended never reaches SGE.
"""

from datetime import date
import logging
import uuid

from app.core.settings import get_enedis_sge_settings
from app.enums.pdl_class import PDLClassEnum
from app.models.pdl import PDL
from app.services import consommation_pdl_enedis as consommation_pdl_enedis_service
from app.worker.app import procrastinate_app
from app.worker.retry import enedis_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

CONSOMMATIONS_ENEDIS_QUEUE = "enedis-consommations"


@procrastinate_app.task(
    name=consommation_pdl_enedis_service.FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME,
    queue=CONSOMMATIONS_ENEDIS_QUEUE,
    retry=enedis_retry_strategy(),
)
async def fetch_consommations_enedis(
    *,
    pdl_id: str,
    date_debut: str | None = None,
    date_fin: str | None = None,
) -> dict:
    """Fetch monthly Enedis consumptions for one PDL and upsert them.

    Args are JSON-serializable: ``pdl_id`` is a UUID string, dates are ISO
    strings (the original user request — bounds are recomputed here so the
    "last completed month" cap stays correct whenever the job runs).
    """
    if not get_enedis_sge_settings().sync_enabled:
        logger.info(
            "Enedis consumption fetch skipped for PDL %s: sync disabled", pdl_id
        )
        return {"pdl_id": pdl_id, "status": "skipped_sync_disabled"}

    session_factory = require_session_factory()
    async with session_factory() as session:
        pdl = await session.get(PDL, uuid.UUID(pdl_id))
        if pdl is None:
            logger.info(
                "Enedis consumption fetch skipped: PDL %s no longer exists", pdl_id
            )
            return {"pdl_id": pdl_id, "status": "pdl_not_found"}
        if pdl.energy_class != PDLClassEnum.electricite:
            logger.info(
                "Enedis consumption fetch skipped: PDL %s is not électricité (%s)",
                pdl_id,
                pdl.energy_class,
            )
            return {"pdl_id": pdl_id, "status": "not_electricite"}

        summary = (
            await consommation_pdl_enedis_service.fetch_and_upsert_consommations_enedis(
                session,
                pdl,
                date_debut=date.fromisoformat(date_debut) if date_debut else None,
                date_fin=date.fromisoformat(date_fin) if date_fin else None,
            )
        )

    return {"pdl_id": pdl_id, "status": "ok", **summary.model_dump(mode="json")}
