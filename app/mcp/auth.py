"""Authentication of the MCP server: bearer token → IPPER user.

Two ways in, one principal out:

- :class:`McpKeyVerifier` runs at the HTTP layer of FastMCP for a personal key
  (``Authorization: Bearer <key>``, ``app/services/mcp_key.py``). It validates
  the key and the account once per request and stores the resulting principal
  in the access token claims.
- The OAuth proxy of ``app/mcp/oauth.py`` does the same for the JWTs it issues
  to interactive clients authenticated through the identity provider, filling the same
  claims (the key id is then absent, the OAuth client id present).
- :func:`mcp_user_dependency` runs inside the toolbox FastAPI app, where it
  replaces ``current_user_dependency``: every ``authorize()`` of the toolbox
  routes then applies the user's roles, exactly as for a JWT user, whatever
  the way in.

Both ways carry the *scopes* of the server: what the assistant may attempt on
behalf of the account (``lecture``, ``ecriture``), never the rights of the
account itself, which the permission engine applies per organisme on every
call. The write scope exists only where the environment exposes the write
tools (``MCP_WRITE_MODE``); the write mode middleware refuses a write tool to
a token that lacks it.
"""

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any
from uuid import UUID

from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token

from app.core.settings import get_mcp_settings
from app.db.database import session_scope
from app.enums.mcp_write_mode import McpWriteModeEnum
from app.exceptions.base import BaseError
from app.exceptions.mcp_key import McpKeyInvalidError
from app.schemas.user import UserResponse
from app.services.mcp_key import authenticate_mcp_key


logger = logging.getLogger(__name__)

# Claims carried by the FastMCP access token between the HTTP layer and the tools.
CLAIM_USER = "user"
CLAIM_MCP_KEY_ID = "mcp_key_id"
CLAIM_OAUTH_CLIENT_ID = "oauth_client_id"
CLAIM_OAUTH_CLIENT_NAME = "oauth_client_name"

# OAuth scopes of the server, shown on the consent page and carried by every
# access token. Their labels (consent page, admin page) live with the clients.
MCP_SCOPE_READ = "lecture"
MCP_SCOPE_WRITE = "ecriture"


def offered_scopes(write_mode: McpWriteModeEnum) -> list[str]:
    """The scopes the server offers: reading always, writing when the tools exist."""
    if write_mode is McpWriteModeEnum.disabled:
        return [MCP_SCOPE_READ]
    return [MCP_SCOPE_READ, MCP_SCOPE_WRITE]


def resolve_requested_scopes(
    requested: list[str] | None, offered: list[str]
) -> list[str]:
    """Scopes granted to a client out of what it asked for.

    A client that asks for nothing (Claude Code, Claude) gets everything the
    server offers; one that asks for a subset gets that subset; unknown scopes
    are dropped. An empty result means nothing it asked for exists here.
    """
    if not requested:
        return list(offered)
    return [scope for scope in offered if scope in requested]


@dataclass(frozen=True)
class McpPrincipal:
    """The user the MCP server acts as, and what identified them.

    Exactly one of ``mcp_key_id`` (personal key) and ``oauth_client_id`` (OAuth
    client registered by an interactive MCP client) is set. ``oauth_client_name``
    is the name that client declared (``Claude Code``, ``Le Chat``...).
    """

    user: UserResponse
    mcp_key_id: UUID | None = None
    oauth_client_id: str | None = None
    oauth_client_name: str | None = None

    @property
    def display_name(self) -> str:
        """Human-readable name of the user, like the JWT auth context builds it."""
        full_name = f"{self.user.prenom or ''} {self.user.nom or ''}".strip()
        return full_name or self.user.email


class McpKeyVerifier(TokenVerifier):
    """FastMCP token verifier backed by the personal MCP keys.

    FastMCP injects nothing, so the verifier opens its own database session;
    ``session_factory`` lets a test hand it one, the application default is
    the global factory (resolved at call time, once the pool is connected).

    A key carries every scope the server offers (``scopes`` defaults to those
    of the configured write mode): its owner has the full delegation.
    """

    def __init__(
        self,
        session_factory: Callable[[], Any] | None = None,
        scopes: list[str] | None = None,
    ) -> None:
        super().__init__()
        self._session_factory = session_factory
        self._scopes = scopes

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            async with session_scope(self._session_factory) as session:
                key, user = await authenticate_mcp_key(session, token)
        except BaseError as exc:
            # FastMCP answers 401 whatever the reason; keep the reason in the logs.
            logger.warning("MCP key refused: %s", exc.message)
            return None

        scopes = self._scopes
        if scopes is None:
            scopes = offered_scopes(get_mcp_settings().write_mode)
        return AccessToken(
            token=token,
            client_id=str(user.id),
            scopes=scopes,
            expires_at=int(key.expires_at.timestamp()) if key.expires_at else None,
            claims={
                CLAIM_USER: user.model_dump(mode="json"),
                CLAIM_MCP_KEY_ID: str(key.id),
            },
        )


def current_mcp_principal() -> McpPrincipal:
    """Principal of the MCP request being served (raises if unauthenticated)."""
    token = get_access_token()
    if token is None or CLAIM_USER not in token.claims:
        raise McpKeyInvalidError()
    mcp_key_id = token.claims.get(CLAIM_MCP_KEY_ID)
    return McpPrincipal(
        user=UserResponse.model_validate(token.claims[CLAIM_USER]),
        mcp_key_id=UUID(mcp_key_id) if mcp_key_id else None,
        oauth_client_id=token.claims.get(CLAIM_OAUTH_CLIENT_ID),
        oauth_client_name=token.claims.get(CLAIM_OAUTH_CLIENT_NAME),
    )


async def mcp_user_dependency() -> UserResponse:
    """Toolbox replacement of ``current_user_dependency``: the key owner."""
    return current_mcp_principal().user
