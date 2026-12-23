"""Integration tests for the public runtime configuration endpoint."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.identity_provider import get_identity_provider

from tests.utils.api import build_api_url


OIDC_SECRET = "oidc-client-secret-value"  # pragma: allowlist secret


def _provider(name: str, authorization_url: str, client_id: str, scopes: tuple):
    provider = MagicMock()
    provider.provider_name = name
    provider.client_id = client_id
    provider.client_secret = OIDC_SECRET
    provider.scopes = scopes
    provider.authorization_url = AsyncMock(return_value=authorization_url)
    return provider


@pytest.fixture
def proconnect_provider(integration_app):
    """ProConnect as the OIDC provider of the environment."""
    provider = _provider(
        "ProConnect",
        "https://proconnect.test/api/v2/authorize",
        "proconnect-client-id",
        ("openid", "given_name", "usual_name", "email", "uid", "siret"),
    )
    integration_app.dependency_overrides[get_identity_provider] = lambda: provider
    yield provider
    integration_app.dependency_overrides.pop(get_identity_provider, None)


@pytest.fixture
def oidc_provider(integration_app):
    """Another OIDC provider (the compose Keycloak) as identity provider."""
    provider = _provider(
        "Keycloak",
        "http://localhost:8180/realms/ipper/protocol/openid-connect/auth",
        "ipper",
        ("openid", "email", "profile"),
    )
    integration_app.dependency_overrides[get_identity_provider] = lambda: provider
    yield provider
    integration_app.dependency_overrides.pop(get_identity_provider, None)


class TestConfigurationEndpoint:
    """GET /api/v1/config — public values of the identity provider only."""

    async def test_configuration_is_public(
        self, async_integration_client, proconnect_provider
    ):
        """
        GIVEN no authentication at all and ProConnect as identity provider
        WHEN requesting the runtime configuration
        THEN it is served with the ProConnect values in camelCase
        """
        response = await async_integration_client.get(build_api_url("config"))

        assert response.status_code == 200
        payload = response.json()
        assert payload["authProviderName"] == "ProConnect"
        assert payload["clientId"] == "proconnect-client-id"
        assert payload["authorizationUrl"] == "https://proconnect.test/api/v2/authorize"
        assert payload["scope"] == "openid given_name usual_name email uid siret"

    async def test_configuration_of_a_generic_oidc_provider(
        self, async_integration_client, oidc_provider
    ):
        """
        GIVEN another OIDC provider as identity provider
        WHEN requesting the runtime configuration
        THEN its name, authorize endpoint, client id and scopes are served
        """
        response = await async_integration_client.get(build_api_url("config"))

        assert response.status_code == 200
        payload = response.json()
        assert payload["authProviderName"] == "Keycloak"
        assert payload["authorizationUrl"] == (
            "http://localhost:8180/realms/ipper/protocol/openid-connect/auth"
        )
        assert payload["clientId"] == "ipper"
        assert payload["scope"] == "openid email profile"
        assert OIDC_SECRET not in response.text

    async def test_the_connector_name_comes_with_the_connector_url(
        self, async_integration_client, proconnect_provider
    ):
        """
        GIVEN the runtime configuration response
        WHEN reading the MCP connector fields
        THEN the URL and the proposed name are both set or both absent
        """
        response = await async_integration_client.get(build_api_url("config"))

        assert response.status_code == 200
        payload = response.json()
        assert (payload["mcpUrl"] is None) == (payload["mcpConnectorName"] is None)

    async def test_configuration_never_leaks_the_client_secret(
        self, async_integration_client, proconnect_provider
    ):
        """
        GIVEN the runtime configuration response
        WHEN inspecting the raw body
        THEN neither the secret value nor a secret field appears in it
        """
        response = await async_integration_client.get(build_api_url("config"))

        assert response.status_code == 200
        assert "secret" not in response.text.lower()
        assert OIDC_SECRET not in response.text
