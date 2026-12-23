"""Identity provider of the environment (``OIDC_*`` settings)."""

from functools import lru_cache

from app.core.settings import get_oidc_settings
from app.services.identity_provider.base import (
    ConnexionIdp,
    Identite,
    IdentityProvider,
)
from app.services.identity_provider.oidc import OidcIdentityProvider


__all__ = ["ConnexionIdp", "Identite", "IdentityProvider", "get_identity_provider"]


@lru_cache
def get_identity_provider() -> IdentityProvider:
    """The adapter of the configured provider (one instance per process)."""
    return OidcIdentityProvider(get_oidc_settings())
