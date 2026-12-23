"""Construction of the ADICT client and token provider from the settings.

In mock mode (``GRDF_ADICT_MOCK_ENABLED=true``) both get the fixtures-backed
``httpx.MockTransport``: the real client, parsing, error mapping and token
refresh run unchanged, only the network is replaced.
"""

from functools import lru_cache

from app.core.settings import GrdfAdictSettings, get_grdf_adict_settings
from app.exceptions.grdf import GrdfNotConfiguredError
from app.integrations.grdf.auth import TokenProvider
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.ratelimit import get_rate_limiter


#: Placeholder URLs of the mock mode (never reached: the transport answers).
MOCK_API_BASE_URL = "https://mock.grdf.invalid/adict/bas/v6"
MOCK_TOKEN_URL = "https://mock.grdf.invalid/oauth2/token"


def require_connection_settings(settings: GrdfAdictSettings) -> None:
    """Raise :class:`GrdfNotConfiguredError` naming the missing real-mode settings."""
    missing = [
        env_name
        for env_name, value in (
            ("GRDF_ADICT_API_BASE_URL", settings.api_base_url),
            ("GRDF_ADICT_TOKEN_URL", settings.token_url),
            ("GRDF_ADICT_CLIENT_ID", settings.client_id),
            ("GRDF_ADICT_CLIENT_SECRET", settings.client_secret.get_secret_value()),
            ("GRDF_ADICT_SCOPE", settings.scope),
        )
        if not value
    ]
    if missing:
        raise GrdfNotConfiguredError(missing)


def _mock_transport():
    from app.integrations.grdf.mock.mock_grdf_service import build_mock_transport

    return build_mock_transport()


@lru_cache
def get_token_provider() -> TokenProvider:
    """The process-wide token provider (the token lives ~4 hours)."""
    settings = get_grdf_adict_settings()
    if settings.mock_enabled:
        return TokenProvider(
            token_url=settings.token_url or MOCK_TOKEN_URL,
            client_id=settings.client_id or "mock",
            client_secret=settings.client_secret,
            scope=settings.scope or "/adict/bas/v6",
            timeout=settings.timeout_seconds,
            transport=_mock_transport(),
        )
    require_connection_settings(settings)
    return TokenProvider(
        token_url=settings.token_url,
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        scope=settings.scope,
        timeout=settings.timeout_seconds,
    )


def get_grdf_adict_client() -> GrdfAdictClient:
    """A new client (own connection pool) sharing the process token and limiter.

    Use it as an async context manager, or ``aclose()`` it.
    """
    settings = get_grdf_adict_settings()
    token_provider = get_token_provider()
    if settings.mock_enabled:
        return GrdfAdictClient(
            base_url=settings.api_base_url or MOCK_API_BASE_URL,
            token_provider=token_provider,
            timeout=settings.timeout_seconds,
            transport=_mock_transport(),
            rate_limiter=get_rate_limiter(),
        )
    require_connection_settings(settings)
    return GrdfAdictClient(
        base_url=settings.api_base_url,
        token_provider=token_provider,
        timeout=settings.timeout_seconds,
        rate_limiter=get_rate_limiter(),
    )
