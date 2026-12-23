"""The scopes the MCP server offers and grants (pure, no database)."""

import pytest

from app.enums.mcp_write_mode import McpWriteModeEnum
from app.mcp.auth import (
    MCP_SCOPE_READ,
    MCP_SCOPE_WRITE,
    offered_scopes,
    resolve_requested_scopes,
)


@pytest.mark.parametrize(
    ("write_mode", "expected"),
    [
        pytest.param(McpWriteModeEnum.disabled, [MCP_SCOPE_READ], id="disabled"),
        pytest.param(
            McpWriteModeEnum.confirm, [MCP_SCOPE_READ, MCP_SCOPE_WRITE], id="confirm"
        ),
        pytest.param(
            McpWriteModeEnum.enabled, [MCP_SCOPE_READ, MCP_SCOPE_WRITE], id="enabled"
        ),
    ],
)
def test_the_write_scope_is_offered_only_where_the_write_tools_exist(
    write_mode, expected
):
    # GIVEN the write mode of the environment
    # WHEN the offered scopes are computed
    # THEN writing is offered unless the write tools are disabled
    assert offered_scopes(write_mode) == expected


OFFERED = [MCP_SCOPE_READ, MCP_SCOPE_WRITE]


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        pytest.param(None, OFFERED, id="nothing asked: everything offered"),
        pytest.param([], OFFERED, id="empty list: everything offered"),
        pytest.param([MCP_SCOPE_READ], [MCP_SCOPE_READ], id="a subset"),
        pytest.param(
            [MCP_SCOPE_WRITE, MCP_SCOPE_READ],
            OFFERED,
            id="everything, in the offered order",
        ),
        pytest.param(
            [MCP_SCOPE_READ, "admin"], [MCP_SCOPE_READ], id="unknown scope dropped"
        ),
        pytest.param(["admin"], [], id="only unknown scopes: nothing"),
    ],
)
def test_a_client_gets_the_offered_part_of_what_it_asks_for(requested, expected):
    # GIVEN the scopes a client asked for
    # WHEN they are resolved against the offered ones
    # THEN it gets everything when it asked for nothing, the offered subset otherwise
    assert resolve_requested_scopes(requested, OFFERED) == expected
