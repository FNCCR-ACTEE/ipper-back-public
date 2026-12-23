"""The name proposed for the MCP connector in the assistants (pure, no settings)."""

from typing import get_args

import pytest

from app.core.settings import EnvironmentName
from app.mcp.oauth import mcp_connector_name


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        pytest.param("ademe-production", "ipper-oauth", id="production: no label"),
        pytest.param("develop", "ipper-develop-oauth", id="develop"),
        pytest.param("review", "ipper-review-oauth", id="review app"),
    ],
)
def test_the_connector_name_carries_the_environment_except_in_production(
    environment, expected
):
    # GIVEN the environment of the deployment
    # WHEN the connector name is built
    # THEN it names the environment, except in production, and says oauth
    assert mcp_connector_name(environment) == expected


@pytest.mark.parametrize("environment", get_args(EnvironmentName))
def test_every_connector_name_is_a_valid_client_identifier(environment):
    # GIVEN every canonical environment name
    # WHEN the connector name is built
    name = mcp_connector_name(environment)
    # THEN it is a lowercase dash-separated identifier the clients accept as is
    assert name.startswith("ipper-")
    assert name.endswith("-oauth")
    assert name == name.lower()
    assert all(char.isalnum() or char == "-" for char in name)
