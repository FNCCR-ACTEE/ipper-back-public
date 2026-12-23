"""The tools exposed by the MCP server: names, exclusions and annotations.

Built from the real toolbox, so a renamed handler, a missing router or a
wrong exclusion pattern shows up here rather than in a client.
"""

import importlib
import pkgutil
from typing import get_args

from fastmcp.tools import Tool
import pytest

from app.core.settings import EnvironmentName
from app.mcp.middleware import MCP_WRITE_TAG
import app.mcp.routes as mcp_routes
from app.mcp.server import (
    MCP_REPLACING_POST_OPERATIONS,
    MCP_TOOL_DESCRIPTIONS,
    MCP_TOOL_NAMES,
    build_mcp_server,
    mcp_server_name,
)
from app.mcp.toolbox import create_mcp_toolbox_app


ENERGY_DATA_TOOLS = {
    # Consommations of network PDLs
    "consommations_pdl",
    "consommations_pdl_annuelles",
    "detail_consommation_pdl",
    "saisir_consommation_pdl",
    "modifier_consommation_pdl",
    "arbitrer_consommation_pdl",
    "supprimer_consommation_pdl",
    # Water meters
    "consommations_eau",
    "consommations_eau_site",
    "saisir_consommations_eau",
    "modifier_consommation_eau",
    "supprimer_consommations_eau",
    # Livraisons of off-network PDLs
    "livraisons_pdl",
    "livraisons_pdl_annuelles",
    "detail_livraison",
    "saisir_livraison",
    "modifier_livraison",
    "supprimer_livraison",
    # Public lighting
    "consommations_eclairage_public",
    "detail_consommation_eclairage_public",
    "saisir_consommation_eclairage_public",
    "modifier_consommation_eclairage_public",
    "supprimer_consommation_eclairage_public",
    # Vehicle fleet
    "consommations_vehicules",
    "detail_consommation_vehicules",
    "modifier_consommation_vehicules",
    "supprimer_consommation_vehicules",
}

# Handlers of the included routers that must not become tools: full
# replacements, bulk deletions, the resetting vehicle POST, the per-site views
# (covered by consommations_site) and the conversion rates hidden from OpenAPI.
EXCLUDED_HANDLERS = {
    "export_pdls_xlsx",
    "replace_consommation_pdl_endpoint",
    "replace_livraison_pdl_endpoint",
    "delete_consommations_pdl_by_pdl_id",
    "delete_livraisons_pdl_by_pdl_endpoint",
    "create_vehicle_consumption",
    "create_consommations_eau",
    "list_consommations_pdl_mensuelles_by_site",
    "list_consommations_pdl_annuelles_by_site",
    "list_livraisons_pdl_mensuelles_by_site",
    "list_livraisons_pdl_annuelles_by_site",
    "list_conversion_rates",
}


@pytest.fixture
async def tools() -> dict[str, Tool]:
    """Every tool of the server, by its model-facing name."""
    server = build_mcp_server()
    return {tool.name: tool for tool in await server.list_tools(run_middleware=False)}


def test_tool_name_tables_are_consistent():
    # GIVEN the tables of names and descriptions of the included API routes
    # WHEN comparing their keys
    # THEN every described handler is also renamed (a typo in one table would
    # otherwise silently drop the description or expose the handler name)
    assert set(MCP_TOOL_DESCRIPTIONS) <= set(MCP_TOOL_NAMES)
    assert MCP_REPLACING_POST_OPERATIONS <= set(MCP_TOOL_NAMES)


@pytest.mark.asyncio
async def test_every_renamed_handler_is_an_exposed_tool(tools):
    # GIVEN the server built from the toolbox
    # WHEN listing its tools
    # THEN each handler of MCP_TOOL_NAMES exists under its model-facing name
    missing = set(MCP_TOOL_NAMES.values()) - set(tools)
    assert missing == set()


@pytest.mark.asyncio
async def test_energy_data_tools_are_exposed(tools):
    # GIVEN the server built from the toolbox
    # WHEN listing its tools
    # THEN the consommations, livraisons, lighting and vehicle tools are there
    assert ENERGY_DATA_TOOLS <= set(tools)


@pytest.mark.asyncio
async def test_excluded_routes_are_not_tools(tools):
    # GIVEN the server built from the toolbox
    # WHEN listing its tools
    # THEN no excluded handler leaks, under its own name or a renamed one
    assert EXCLUDED_HANDLERS.isdisjoint(tools)
    assert EXCLUDED_HANDLERS.isdisjoint(MCP_TOOL_NAMES)


@pytest.mark.asyncio
async def test_read_tools_are_read_only_and_untagged(tools):
    # GIVEN a GET tool of an included router
    tool = tools["consommations_pdl"]

    # THEN it is read-only and outside the write mode
    assert tool.annotations.read_only_hint is True
    assert MCP_WRITE_TAG not in tool.tags


@pytest.mark.asyncio
async def test_write_tools_carry_the_write_tag(tools):
    # GIVEN the non-GET tools of the included routers
    write_tools = {
        name
        for name in ENERGY_DATA_TOOLS
        if not name.startswith(("consommations_", "livraisons_", "detail_"))
    }

    # THEN each one is tagged for the write mode middleware
    assert all(MCP_WRITE_TAG in tools[name].tags for name in write_tools)


@pytest.mark.asyncio
async def test_additive_post_is_not_destructive(tools):
    # GIVEN a POST that only adds a record (409 when it already exists)
    tool = tools["saisir_consommation_pdl"]

    # THEN the client is not warned about overwriting
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.idempotent_hint is False


@pytest.mark.asyncio
async def test_replacing_post_is_destructive_and_idempotent(tools):
    # GIVEN the POST that replaces the record of the same OP and year
    tool = tools["saisir_consommation_eclairage_public"]

    # THEN it is annotated like a PUT
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.idempotent_hint is True


@pytest.mark.asyncio
async def test_dedicated_data_tools_are_exposed(tools):
    # GIVEN the server built from the toolbox
    # WHEN listing its tools
    # THEN the vehicle entry and the guarded PDL data deletion are there
    assert {
        "saisir_consommation_vehicules",
        "recapitulatif_suppression_consommations_pdl",
        "supprimer_consommations_pdl",
    } <= set(tools)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "corriger_consommation_pdl",
        "saisir_consommations_pdl",
        "saisir_consommations_eau",
        "saisir_consommation_vehicules",
    ],
)
async def test_idempotent_post_is_replayable_and_not_destructive(tools, name):
    # GIVEN a POST that converges on the same state when replayed
    tool = tools[name]

    # THEN it is a non-destructive, idempotent write
    assert MCP_WRITE_TAG in tool.tags
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.idempotent_hint is True


@pytest.mark.asyncio
async def test_water_tools_are_scoped_to_the_water_meter(tools):
    # GIVEN the water meter tools of the API router and the toolbox
    historique = tools["consommations_eau"]
    du_site = tools["consommations_eau_site"]
    correction = tools["modifier_consommation_eau"]
    suppression = tools["supprimer_consommations_eau"]

    # THEN the two reads are read-only and the writes are writes, the
    # deletion being destructive
    assert historique.annotations.read_only_hint is True
    assert du_site.annotations.read_only_hint is True
    assert MCP_WRITE_TAG not in du_site.tags
    assert MCP_WRITE_TAG in correction.tags
    assert correction.annotations.destructive_hint is True
    assert MCP_WRITE_TAG in suppression.tags
    assert suppression.annotations.destructive_hint is True


@pytest.mark.asyncio
async def test_bulk_delivery_entry_is_an_additive_write(tools):
    # GIVEN the bulk delivery entry, which may create duplicates on request
    tool = tools["saisir_livraisons"]

    # THEN it is a write tool annotated like an additive POST
    assert MCP_WRITE_TAG in tool.tags
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.idempotent_hint is False


@pytest.mark.asyncio
async def test_pdl_data_deletion_is_guarded_by_a_read_only_recap(tools):
    # GIVEN the recap and the bulk deletion of a PDL's data
    recap = tools["recapitulatif_suppression_consommations_pdl"]
    deletion = tools["supprimer_consommations_pdl"]

    # THEN the recap reads only, the deletion is a destructive write
    assert recap.annotations.read_only_hint is True
    assert MCP_WRITE_TAG not in recap.tags
    assert MCP_WRITE_TAG in deletion.tags
    assert deletion.annotations.destructive_hint is True
    assert deletion.annotations.idempotent_hint is True


@pytest.mark.asyncio
async def test_delete_is_destructive(tools):
    # GIVEN a DELETE tool
    tool = tools["supprimer_livraison"]

    # THEN the client is warned
    assert tool.annotations.destructive_hint is True
    assert MCP_WRITE_TAG in tool.tags


def _toolbox_route_operation_ids() -> set[str]:
    """operationIds set explicitly by the toolbox's own routes (app/mcp/routes)."""
    operation_ids = set()
    for module_info in pkgutil.iter_modules(mcp_routes.__path__):
        module = importlib.import_module(f"{mcp_routes.__name__}.{module_info.name}")
        operation_ids |= {route.operation_id for route in module.router.routes}
    return operation_ids


@pytest.mark.asyncio
async def test_every_included_api_route_is_renamed_or_excluded(tools):
    # GIVEN the operationIds of the toolbox, minus those of its own routes:
    # what is left are the handler names of the API routers included as-is
    paths = create_mcp_toolbox_app().openapi()["paths"]
    operation_ids = {
        op["operationId"] for path in paths.values() for op in path.values()
    }
    handlers = operation_ids - _toolbox_route_operation_ids()
    assert "replace_pdl_rattachement" in handlers

    # WHEN listing the tools of the server
    # THEN none is exposed under its English handler name: a new API route
    # must get a tool name in MCP_TOOL_NAMES or be excluded
    assert handlers.isdisjoint(tools)


@pytest.mark.asyncio
async def test_rattachement_change_is_guarded_by_a_read_only_recap(tools):
    # GIVEN the recap and the change of attachment of a PDL
    recap = tools["recapitulatif_rattachement_pdl"]
    change = tools["modifier_rattachement_pdl"]

    # THEN the recap reads only, the change (PUT) is a destructive write
    assert recap.annotations.read_only_hint is True
    assert MCP_WRITE_TAG not in recap.tags
    assert MCP_WRITE_TAG in change.tags
    assert change.annotations.destructive_hint is True
    assert change.annotations.idempotent_hint is True


@pytest.mark.asyncio
async def test_armoire_tools_are_writes(tools):
    # GIVEN the creation (POST) and the update (PATCH) of an armoire
    creation = tools["creer_armoire"]
    update = tools["modifier_armoire"]

    # THEN the creation is additive, the update overwrites fields
    assert MCP_WRITE_TAG in creation.tags
    assert creation.annotations.destructive_hint is False
    assert MCP_WRITE_TAG in update.tags
    assert update.annotations.destructive_hint is True


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        pytest.param("ademe-production", "IPPER MCP", id="production: no label"),
        pytest.param("develop", "IPPER DEVELOP MCP", id="develop"),
        pytest.param("review", "IPPER REVIEW APP MCP", id="review app"),
        pytest.param("ademe-recette", "IPPER ADEME RECETTE MCP", id="ademe recette"),
    ],
)
def test_the_server_name_carries_the_environment_except_in_production(
    environment, expected
):
    # GIVEN the environment of the deployment
    # WHEN the server name is built
    # THEN it names the environment, except in production
    assert mcp_server_name(environment) == expected


@pytest.mark.parametrize("environment", get_args(EnvironmentName))
def test_every_environment_has_a_readable_server_name(environment):
    # GIVEN every canonical environment name
    # WHEN the server name is built
    # THEN it starts and ends like the others, with no dash left in the label
    name = mcp_server_name(environment)
    assert name.startswith("IPPER ")
    assert name.endswith(" MCP")
    assert "-" not in name
