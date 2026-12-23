"""
api.py

Contient FastAPI app et config

"""

import logging

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastmcp.utilities.lifespan import combine_lifespans
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from app.controllers.documentation import router as docs_router
from app.controllers.v1.controller import router as api_router
from app.core.constants import (
    APP_CONTACT,
    APP_DESCRIPTION,
    APP_LICENSE_INFO,
    APP_NAME,
)
from app.core.logging_config import setup_logging
from app.core.otel import setup_otel_exporters
from app.core.sentry import setup_sentry
from app.core.settings import get_mcp_settings, get_settings
from app.exceptions.base import BaseError
from app.exceptions.handler import (
    base_error_handler,
    request_validation_error_handler,
)
from app.mcp.server import get_mcp_http_app, mount_mcp
from app.middlewares.audit import AuditHttpMiddleware
from app.middlewares.auth_context import AuthContextMiddleware
from app.middlewares.logging import LoggingMiddleware
from app.partner_api import create_partner_app
from app.routes_sorter import reorder_routes


# Setup logging first (configures standard handlers from logging.conf)
setup_logging()

# Setup Sentry
setup_sentry()

# Setup OpenTelemetry AFTER logging to add OTEL handlers on top
setup_otel_exporters()

logger = logging.getLogger(__name__)


def create_app(lifespan) -> FastAPI:
    settings = get_settings()

    # The MCP session manager is started by the lifespan of the mounted MCP
    # app: chain it after the caller's, here rather than in main.py, so any
    # construction of the app (tests included) gets a working ``/api/mcp``.
    if get_mcp_settings().enabled:
        lifespan = combine_lifespans(lifespan, get_mcp_http_app().lifespan)

    # Auto-generated documentation routes are disabled: /api/docs and
    # /api/openapi.json are served by app.controllers.documentation, which
    # adds the same-origin Authorize pre-fill and the bijective logout
    # bridge. The partner sub-app keeps its own auto-generated docs.
    app = FastAPI(
        title=APP_NAME,
        description=APP_DESCRIPTION,
        version=settings.version,
        contact=APP_CONTACT,
        license_info=APP_LICENSE_INFO,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    app.add_middleware(LoggingMiddleware)
    # Audit middlewares LIFO
    app.add_middleware(AuditHttpMiddleware)
    app.add_middleware(AuthContextMiddleware)

    app.include_router(
        reorder_routes(api_router),
        prefix=f"{settings.api_prefix}/{settings.default_api_version}",
    )
    app.include_router(docs_router)

    # Public partner sub-application: key-authenticated read surface with its own
    # OpenAPI schema and Swagger UI (/api/partner/docs). Network exposure without
    # VPN is an infra/reverse-proxy concern, handled outside the app (prod only).
    app.mount(f"{settings.api_prefix}/partner", create_partner_app())

    # MCP server: tools acting as the user, authenticated by a personal key or,
    # with MCP_OAUTH_ENABLED, through the identity provider. Opt-in per environment
    # through MCP_ENABLED.
    if get_mcp_settings().enabled:
        mount_mcp(app)

    app.add_exception_handler(BaseError, base_error_handler)
    app.add_exception_handler(RequestValidationError, request_validation_error_handler)

    @app.get("/")
    async def root():
        # Stray visitors land on the front rather than the API docs.
        return RedirectResponse(url=settings.front_url)

    @app.get("/health")
    async def health_check():
        """Health check endpoint for CI/CD and container orchestration."""
        return {"status": "healthy", "environment": settings.environment}

    logger.info(f"Toutes les routes ont été importées en env {settings.environment}")

    # Opentelemetry instrumentation
    FastAPIInstrumentor.instrument_app(app)

    return app
