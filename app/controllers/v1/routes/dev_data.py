"""Dev-only helper endpoints to fill the environment with mock data.

HTTP counterpart of the ``fill-conso-data`` CLI, so testers on non-production
environments can fill ``consommation_pdl`` without shell access. Guarded at
request time: refused on the ADEME production environments and whenever the
SGE mock is disabled (``ENEDIS_SGE_MOCK_ENABLED``), so it can never trigger
real SGE traffic.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.core.settings import get_enedis_sge_settings, get_settings
from app.db.database import get_db
from app.schemas.dev_data import DevConsoFillRequest, DevConsoFillResponse
from app.services.enedis_sync import defer_mock_conso_backfills


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dev-data", dependencies=[Depends(current_user_dependency)])

#: ADEME production environments where the dev-data helpers must never run.
_BLOCKED_ENVIRONMENTS = {"ademe-production", "ademe-preproduction"}


@router.post(
    "/fill-conso",
    summary="Fill consumption data through the Enedis mock pipeline (dev only)",
    description=(
        "Enqueue one full-history mock Enedis backfill per organisme public "
        "holding an active Enedis collection consent (optionally restricted "
        "to the given OP ids). The Procrastinate worker must be running: "
        "`consommation_pdl` is filled asynchronously once the jobs execute. "
        "Only available outside ADEME production and with the SGE mock enabled."
    ),
    response_model=DevConsoFillResponse,
    responses={
        202: {"description": "Backfills enqueued"},
        403: {"description": "Not available on this environment"},
        409: {"description": "SGE mock is disabled"},
    },
    status_code=202,
)
async def fill_conso_data(
    body: DevConsoFillRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> DevConsoFillResponse:
    """Enqueue mock Enedis backfills for consented OPs (dev helper)."""
    if get_settings().environment in _BLOCKED_ENVIRONMENTS:
        raise HTTPException(
            status_code=403,
            detail="Dev-data endpoints are not available on this environment.",
        )

    if not get_enedis_sge_settings().mock_enabled:
        raise HTTPException(
            status_code=409,
            detail=(
                "ENEDIS_SGE_MOCK_ENABLED is false. This endpoint only runs "
                "against the SGE mock — enable it (and restart the "
                "backend/worker) before filling dev data."
            ),
        )

    op_ids = body.op_ids if body else None
    result = await defer_mock_conso_backfills(db, op_ids)

    logger.info(
        "Mock conso fill requested: %d deferred, %d already queued",
        len(result["deferred_op_ids"]),
        len(result["already_queued_op_ids"]),
    )

    return DevConsoFillResponse(**result)
