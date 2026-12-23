"""Port of the identity provider (IdP) behind the application login and the MCP OAuth.

IPPER delegates authentication to one OpenID Connect provider per environment,
described by the ``OIDC_*`` settings: ProConnect on the deployed environments,
the Keycloak of the compose stack in local, any OIDC provider elsewhere. The
rest of the application only sees the :class:`Identite` the adapter returns.
"""

from dataclasses import dataclass
from typing import Protocol

import httpx

from app.enums.login_methode import LoginMethodeEnum


@dataclass(frozen=True)
class Identite:
    """The verified identity of a person, whatever the provider.

    - sub: identifier of the person at the provider (``sub`` claim), checked
      against the ID token; accounts are matched by e-mail, never by ``sub``.
    - siret: SIRET of the person's organisation, None when the provider does
      not carry one: no exclusion check, attachment through an access request.
    """

    sub: str
    email: str
    prenom: str
    nom: str
    siret: str | None


@dataclass(frozen=True)
class ConnexionIdp:
    """Outcome of an authorization code exchange: the identity and its tokens.

    ``id_token`` is kept on the session for the logout (``id_token_hint``).
    """

    identite: Identite
    id_token: str
    refresh_token: str | None


class IdentityProvider(Protocol):
    """What IPPER needs from an OpenID Connect provider.

    - provider_name: label of the provider, served to the front by ``/config``
      (ProConnect button or generic one) and written in the LOGIN audit event.
    - methode: value written in the LOGIN audit event.
    - client_id: OAuth client of IPPER at the provider (public value).
    - scopes: scopes asked by the application login and the MCP login.
    - discovery_url, client_secret, token_endpoint_auth_method: what the
      OAuth proxy of the MCP endpoint needs to act as an IPPER client of the
      provider (server side only, never served).
    """

    provider_name: str
    methode: LoginMethodeEnum
    client_id: str
    scopes: tuple[str, ...]
    discovery_url: str
    client_secret: str
    token_endpoint_auth_method: str

    async def authorization_url(self, client: httpx.AsyncClient) -> str:
        """Authorization endpoint as the browser reaches it."""
        ...

    async def authenticate(
        self,
        code: str,
        nonce: str,
        redirect_uri: str,
        client: httpx.AsyncClient,
    ) -> ConnexionIdp:
        """Exchange an authorization code, verify the ID token, read the identity."""
        ...

    async def fetch_identity(
        self, access_token: str, client: httpx.AsyncClient
    ) -> Identite:
        """The verified identity behind an access token (userinfo endpoint)."""
        ...

    async def logout_url(
        self,
        id_token: str,
        post_logout_redirect_uri: str,
        client: httpx.AsyncClient,
    ) -> str | None:
        """RP-initiated logout URL, None when the provider has no such endpoint."""
        ...
