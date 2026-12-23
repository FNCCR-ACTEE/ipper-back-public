from unittest.mock import patch

from app.core.settings import OidcSettings
from app.services.identity_provider import get_identity_provider
from app.services.identity_provider.oidc import OidcIdentityProvider


class TestGetIdentityProvider:
    def test_oidc_adapter_built_from_the_settings(self):
        """GIVEN the OIDC_* settings of the environment
        WHEN the provider of the environment is asked
        THEN the OIDC adapter is returned with the provider name and defaults
        """
        get_identity_provider.cache_clear()
        oidc_settings = OidcSettings(
            _env_file=None,
            provider_name="ProConnect",
            discovery_url="http://idp.test/.well-known/openid-configuration",
            client_id="ipper",
            client_secret="secret",  # pragma: allowlist secret
        )
        try:
            with patch(
                "app.services.identity_provider.get_oidc_settings",
                return_value=oidc_settings,
            ):
                provider = get_identity_provider()
        finally:
            get_identity_provider.cache_clear()

        assert isinstance(provider, OidcIdentityProvider)
        assert provider.settings is oidc_settings
        assert provider.provider_name == "ProConnect"
        assert provider.discovery_url == oidc_settings.discovery_url
        assert provider.token_endpoint_auth_method == "client_secret_post"
