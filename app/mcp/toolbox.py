"""The MCP toolbox: an internal FastAPI application whose routes become MCP tools.

It is never mounted on the network. FastMCP calls it in-process (ASGI
transport) through ``FastMCP.from_fastapi``, so the only public surface stays
the MCP protocol endpoint (``/api/mcp``).

Its single trick is the dependency override: ``current_user_dependency`` is
replaced by the MCP key owner, so every ``authorize()`` / ``load_and_authorize()``
of the included routes applies the owner's roles unchanged.

Two kinds of routes live here:
- the toolbox's own routes (``app/mcp/routes``), thin layers over the services
  with an explicit ``operation_id`` (= tool name) and a description written
  for the model;
- existing API routers included as-is (parity of permissions and behaviour
  guaranteed), whose tool names are set in ``server.py`` (``MCP_TOOL_NAMES``)
  and whose irrelevant routes are excluded there (``MCP_EXCLUDED_ROUTES``).
"""

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.controllers.dependencies.authorization import current_user_dependency
from app.controllers.v1.routes import (
    armoire_eclairage,
    consommation_eau,
    consommation_eclairage_public,
    consommation_pdl,
    consommation_vehicule,
    declaration_op_enfant,
    demande_acces,
    demande_creation_op,
    livraison_pdl,
    pdl,
    site_consommation,
)
from app.core.settings import get_settings
from app.exceptions.base import BaseError
from app.exceptions.handler import (
    base_error_handler,
    request_validation_error_handler,
)
from app.mcp.auth import mcp_user_dependency
from app.mcp.routes import (
    batiment,
    collecte,
    compte,
    consommation,
    consommation_vehicule as consommation_vehicule_mcp,
    organisme,
    pdl as pdl_mcp,
    site,
    statistique,
    utilisateur,
)


MCP_TOOLBOX_NAME = "IPPER MCP toolbox"


def _operation_id(route: APIRoute) -> str:
    """operationId of the included API routes = handler name (renamed in server.py)."""
    return route.name


def create_mcp_toolbox_app() -> FastAPI:
    toolbox = FastAPI(
        title=MCP_TOOLBOX_NAME,
        version=get_settings().version,
        docs_url=None,
        redoc_url=None,
        generate_unique_id_function=_operation_id,
    )
    toolbox.dependency_overrides[current_user_dependency] = mcp_user_dependency
    toolbox.add_exception_handler(BaseError, base_error_handler)
    toolbox.add_exception_handler(
        RequestValidationError, request_validation_error_handler
    )

    # Toolbox routes (explicit operation_id)
    toolbox.include_router(compte.router)
    toolbox.include_router(organisme.router)
    toolbox.include_router(utilisateur.router)
    toolbox.include_router(site.router)
    toolbox.include_router(batiment.router)
    toolbox.include_router(statistique.router)
    toolbox.include_router(collecte.router)
    toolbox.include_router(pdl_mcp.router)
    toolbox.include_router(consommation.router)
    toolbox.include_router(consommation_vehicule_mcp.router)

    # Existing API routers, included as-is
    toolbox.include_router(declaration_op_enfant.router)
    toolbox.include_router(demande_acces.router)
    toolbox.include_router(demande_creation_op.router)
    toolbox.include_router(pdl.router)
    toolbox.include_router(armoire_eclairage.router)
    toolbox.include_router(site_consommation.router)
    # Their ``site_router`` (per-site monthly / annual views) are left out:
    # ``consommations_site`` already covers them.
    toolbox.include_router(consommation_pdl.router)
    toolbox.include_router(livraison_pdl.router)
    # Water meters: their annual history, the correction of one year and the
    # deletion of several years; the per-site water view is included too, since
    # consommations_site covers energies only. The bulk annual entry is the
    # toolbox route saisir_consommations_eau (two steps), so the API POST is
    # excluded in server.py.
    toolbox.include_router(consommation_eau.router)
    toolbox.include_router(consommation_eau.site_router)
    toolbox.include_router(consommation_vehicule.router)
    toolbox.include_router(consommation_eclairage_public.router)

    return toolbox
