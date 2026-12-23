"""Exception handlers shared by the FastAPI applications (main, partner, MCP toolbox)."""

import logging

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.exceptions.base import BaseError
from app.exceptions.validation import json_safe


logger = logging.getLogger(__name__)


async def base_error_handler(request: Request, exc: BaseError) -> JSONResponse:
    """Render a :class:`BaseError` as the API's standard error payload.

    The body always carries ``message``, ``name`` and ``status_code``. When the
    exception describes the request fields it was raised for, a ``detail``
    array of FastAPI/Pydantic-shaped entries (``type``, ``loc``, ``msg``,
    ``input``) is added next to them: a client reads the same location and code
    it would get from a Pydantic 422.

    5xx are logged as ERROR (with stacktrace) so they surface in Sentry;
    expected 4xx (client errors) are logged as WARNING to avoid Sentry noise.
    """
    log_message = f"{type(exc).__name__}: {exc.message}"
    if exc.status_code >= 500:
        logger.error(log_message, exc_info=exc)
    else:
        logger.warning(log_message)
    content = {
        "message": exc.message,
        "name": exc.name,
        "status_code": exc.status_code,
    }
    # Optional structured data of the error (e.g. OrganismeExcluError).
    details = getattr(exc, "details", None)
    if details is not None:
        content["details"] = details
    # Optional field-level errors, same shape as a Pydantic 422 payload.
    errors = getattr(exc, "errors", None)
    if errors is not None:
        content["detail"] = errors
    # Optional HTTP headers of the error (e.g. Retry-After on a 429).
    headers = getattr(exc, "headers", None)
    return JSONResponse(status_code=exc.status_code, content=content, headers=headers)


async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Render a request validation error as a 422.

    Same payload as FastAPI's default handler, but non-finite floats are echoed
    as strings: ``JSONResponse`` (``allow_nan=False``) would otherwise turn the
    422 into a 500.
    """
    return JSONResponse(
        status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": json_safe(jsonable_encoder(exc.errors()))},
    )
