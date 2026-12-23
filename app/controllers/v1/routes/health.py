"""Health check endpoint.

Provides a secured endpoint for infrastructure monitoring tools
to verify application health (database, reference data).
"""

import logging
import secrets
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from starlette.status import HTTP_401_UNAUTHORIZED, HTTP_503_SERVICE_UNAVAILABLE

from app.core.settings import get_settings
from app.services import health as health_service


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/health",
    tags=["health"],
)


def _verify_health_token(authorization: str | None) -> None:
    """Verify the static health token from the Authorization header.

    The expected format is ``Bearer <token>``.  The token is compared
    in constant time to prevent timing attacks.

    Args:
        authorization: Value of the ``Authorization`` header.

    Raises:
        HTTPException: 401 if the token is missing or invalid.
    """
    settings = get_settings()
    expected_token = settings.health_token

    if not expected_token:
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="Health token is not configured",
        )

    if not authorization:
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
        )

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected: Bearer <token>",
        )

    provided_token = parts[1]

    if not secrets.compare_digest(provided_token, expected_token):
        raise HTTPException(
            status_code=HTTP_401_UNAUTHORIZED,
            detail="Invalid health token",
        )


@router.get(
    "",
    summary="Health check",
    description=(
        "Run basic health probes (database, reference data) and return "
        "the aggregated status. Secured by a static Bearer token."
    ),
    responses={
        200: {"description": "Health check completed (OK or Warning)"},
        401: {"description": "Invalid or missing health token"},
        503: {"description": "A vital probe has failed (KO)"},
    },
)
async def check_health(
    authorization: Annotated[str | None, Header()] = None,
    response_format: Annotated[str | None, Query(alias="format")] = None,
    niveau: Annotated[int | None, Query(alias="niveau")] = None,
):
    """Health check endpoint.

    Query parameters ``format`` (only ``JSON`` accepted) and ``niveau``
    (only ``1`` accepted) are validated but currently ignored — the
    response is always JSON with all probes.
    """
    _verify_health_token(authorization)

    # Validate format parameter (case-insensitive)
    if response_format is not None and response_format.upper() != "JSON":
        raise HTTPException(
            status_code=400,
            detail="Invalid format. Only 'JSON' is supported.",
        )

    # Validate niveau parameter
    if niveau is not None and niveau != 1:
        raise HTTPException(
            status_code=400,
            detail="Invalid niveau. Only 1 is supported.",
        )

    result = await health_service.get_health_status()

    if result["status"] == "KO":
        return JSONResponse(
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
            content=result,
        )

    return result
