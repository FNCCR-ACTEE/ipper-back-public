"""OAuth 2.1 authorization server of the MCP endpoint, backed by the identity provider.

Interactive MCP clients (Claude, Le Chat, ChatGPT) authenticate end users with
no key to copy: the client registers itself (RFC 7591), sends the user to
``/api/mcp/authorize``, IPPER redirects to its identity provider (``OIDC_*``
settings: ProConnect on the deployed environments) with its own client, shows a
consent screen on the way and issues short-lived JWTs of its own. The tools
then act as the IPPER account matching the email of the provider, exactly
like they act as the owner of a personal key.

FastMCP's ``OIDCProxy`` implements the protocol (discovery, dynamic client
registration, PKCE, consent, token issuance and refresh, storage). This module
only adapts it to the provider (fixed login scopes and nonce, identity read
through :class:`IdentityProvider`) and to the IPPER accounts (an unknown email is refused, the
account is reloaded on every call so that its roles and its deactivation apply
at once), reusing the helpers of the application login.

Two things of the proxy are IPPER's own, on top of FastMCP's store:

- the scopes: the server offers ``lecture`` and, where the write tools exist,
  ``ecriture`` (``app/mcp/auth.py``); they are shown on the consent page,
  granted to the client and carried by its tokens, whatever the provider's
  own scopes on the upstream side;
- the authorizations (``user_mcp_authorization``): one row per user and
  client, recorded when tokens are issued, checked on every call and on every
  refresh, so that a revocation from the application cuts the access at once.
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
import hashlib
import logging
import secrets
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.oauth_proxy.models import UpstreamTokenSet
from fastmcp.server.auth.oauth_proxy.upstream import AsyncOAuth2Client
from fastmcp.server.auth.oidc_proxy import OIDCProxy
import httpx
from joserfc.errors import JoseError
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from app.core.constants import MCP_PATH_SUFFIX
from app.core.settings import (
    get_cryptography_settings,
    get_mcp_settings,
    get_settings,
)
from app.db.database import session_scope
from app.exceptions.base import BaseError
from app.exceptions.mcp_oauth import (
    McpOAuthOrganismeExcluError,
    McpOAuthUnknownUserError,
    McpOAuthUserInactiveError,
)
from app.mcp.auth import (
    CLAIM_OAUTH_CLIENT_ID,
    CLAIM_OAUTH_CLIENT_NAME,
    CLAIM_USER,
    resolve_requested_scopes,
)
from app.mcp.oauth_store import build_oauth_client_storage
from app.models.user import User
from app.services.identity_provider import IdentityProvider, get_identity_provider
from app.services.mcp_authorization import (
    bounded_client_name,
    check_authorization_usable,
    effective_scopes,
    get_authorization,
    record_authorization,
    touch_last_used_at,
)
from app.services.organisme_exclu import get_organisme_exclu
from app.services.user import get_user_by_email, load_principal
from app.utils.jwt import derive_secret


logger = logging.getLogger(__name__)

# Claim of the JWT issued to the MCP client (under ``upstream_claims``) naming
# the IPPER account it stands for.
UPSTREAM_CLAIM_USER_ID = "ipper_user_id"
# Identity provider callback, relative to the OAuth base URL
# (``<origin>/api/mcp``). The full URL is a redirect URI of the IPPER client
# at the provider of the environment.
IDP_CALLBACK_PATH = "/auth/callback"
IDP_HTTP_TIMEOUT = 10
# Query parameter of the front login page carrying why the connector refused
# the identity (``compte-inconnu``, ``compte-inactif``): the page shows it.
MCP_LOGIN_ERROR_PARAM = "mcp"
# Redirect URIs a client may register, exact but for the port of a local
# client and the per-connection id of ChatGPT: a registration pretending to
# be an assistant while sending the code elsewhere is refused up front.
# Claude Code: http://localhost:<port>/callback; Claude: claude.ai; ChatGPT:
# the stable URI (RFC 9207 issuer served) or the per-connection one; Le Chat:
# callback.mistral.ai.
ALLOWED_CLIENT_REDIRECT_URIS = [
    "http://localhost:*/callback",
    "http://127.0.0.1:*/callback",
    "https://claude.ai/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://chatgpt.com/connector/oauth/*",
    "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback",
]

# Set while the identity provider callback runs: the upstream client then checks the
# account right after the code exchange, and records why it refused it, so the
# callback can send the browser to the front login page instead of the MCP
# client. ContextVars because FastMCP's callback handler offers no hook.
_in_idp_callback: ContextVar[bool] = ContextVar(
    "mcp_oauth_in_idp_callback", default=False
)
_callback_refusal: ContextVar[str | None] = ContextVar(
    "mcp_oauth_callback_refusal", default=None
)
# Scopes granted to the MCP client, set around every exchange with the
# provider: it answers with its own login scopes and FastMCP would otherwise
# issue them to the client (see :meth:`IpperOAuthProxy._translate_scopes_from_idp`).
_client_scopes: ContextVar[list[str] | None] = ContextVar(
    "mcp_oauth_client_scopes", default=None
)


class _AccountCheckedUpstreamClient:
    """Upstream (identity provider) client that checks the IPPER account after a login.

    Wraps FastMCP's client: ``fetch_token`` runs the account resolution right
    after the authorization code exchange of the callback, while the browser
    is still there, and records the refusal for the callback handler.
    """

    def __init__(
        self,
        inner: AsyncOAuth2Client,
        resolve_account: Callable[[dict[str, Any]], Any],
    ) -> None:
        self._inner = inner
        self._resolve_account = resolve_account

    async def fetch_token(self, url: str, **params: Any) -> dict[str, Any]:
        idp_tokens = await self._inner.fetch_token(url, **params)
        if _in_idp_callback.get():
            try:
                await self._resolve_account(idp_tokens)
            except (
                McpOAuthOrganismeExcluError,
                McpOAuthUnknownUserError,
                McpOAuthUserInactiveError,
            ) as exc:
                _callback_refusal.set(exc.redirect_code)
                raise
        return idp_tokens

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class IpperOAuthProxy(OIDCProxy):
    """FastMCP's OIDC proxy adapted to the identity provider and to the IPPER accounts.

    FastMCP injects nothing, so the proxy opens its own database sessions;
    ``session_factory`` lets a test hand it one (see ``session_scope``).
    """

    def __init__(
        self,
        *,
        mcp_path: str,
        public_origin: str,
        provider: IdentityProvider,
        secret_key: str,
        refresh_token_duration_minutes: int,
        front_url: str,
        scopes: list[str],
        session_factory: Callable[[], AsyncSession] | None = None,
    ) -> None:
        self._provider = provider
        self._session_factory = session_factory
        self._front_login_url = f"{front_url.rstrip('/')}/login"
        self._offered_scopes = list(scopes)
        origin = public_origin.rstrip("/")
        jwt_signing_key = derive_secret("mcp-oauth-jwt", secret_key).hex()
        super().__init__(
            config_url=provider.discovery_url,
            client_id=provider.client_id,
            client_secret=provider.client_secret,
            # The OAuth routes are mounted under the MCP path, the protected
            # resource is the MCP endpoint itself (``<origin><mcp_path>``).
            base_url=f"{origin}{mcp_path}",
            resource_base_url=origin,
            redirect_path=IDP_CALLBACK_PATH,
            token_endpoint_auth_method=provider.token_endpoint_auth_method,
            # Provider access tokens may be opaque (ProConnect): the id_token
            # is the JWT the proxy verifies against the provider JWKS on every
            # MCP call.
            verify_id_token=True,
            jwt_signing_key=jwt_signing_key,
            # The proxy's own state (clients, codes, tokens) in Postgres rather
            # than in a directory of the container: it survives deployments.
            client_storage=build_oauth_client_storage(
                jwt_signing_key=jwt_signing_key, session_factory=session_factory
            ),
            # Same lifetime as the application session.
            fallback_refresh_token_expiry_seconds=refresh_token_duration_minutes * 60,
            require_authorization_consent=True,
            allowed_client_redirect_uris=ALLOWED_CLIENT_REDIRECT_URIS,
            # Advertised in the metadata and registered as the clients' default;
            # not ``required_scopes``, which FastMCP would check against the
            # provider token. :meth:`authorize` grants them.
            valid_scopes=self._offered_scopes,
        )

    # --- MCP client side -------------------------------------------------

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Dynamic registration: the declared name is free text, keep what fits a label."""
        await super().register_client(
            client_info.model_copy(
                update={"client_name": bounded_client_name(client_info.client_name)}
            )
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Grant the server's scopes: all of them to a client that asks for none."""
        scopes = resolve_requested_scopes(params.scopes, self._offered_scopes)
        if not scopes:
            raise AuthorizeError(
                "invalid_scope",
                f"Scopes inconnus: {' '.join(params.scopes or [])}. "
                f"Scopes disponibles: {' '.join(self._offered_scopes)}.",
            )
        return await super().authorize(
            client, params.model_copy(update={"scopes": scopes})
        )

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        """Issue the tokens, then record the authorization they stand for.

        The issued JWT names the account (``upstream_claims``), the client and
        the granted scopes: the row is written from it. A database failure
        here fails the exchange, since :meth:`load_access_token` would refuse
        the tokens anyway.
        """
        token = _client_scopes.set(list(authorization_code.scopes))
        try:
            tokens = await super().exchange_authorization_code(
                client, authorization_code
            )
        finally:
            _client_scopes.reset(token)
        payload = self.jwt_issuer.verify_token(tokens.access_token)
        async with session_scope(self._session_factory) as session:
            await record_authorization(
                session,
                user_id=UUID(payload["upstream_claims"][UPSTREAM_CLAIM_USER_ID]),
                client_id=payload["client_id"],
                client_name=client.client_name,
                scopes=_payload_scopes(payload),
            )
        return tokens

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        """Refresh within the authorization: revoked, inactive or failing → ``invalid_grant``.

        The SDK turns a :class:`TokenError` into the OAuth error answer the
        client understands (it then starts a new authorization); anything
        else would be a 500. The scopes of the new tokens are those the
        refresh token holds, narrowed to what the client asks and to what the
        authorization grants today.
        """
        try:
            payload = self.jwt_issuer.verify_token(
                refresh_token.token,
                expected_token_use="refresh",  # nosec B106 - token use name
            )
            user_id = UUID(payload["upstream_claims"][UPSTREAM_CLAIM_USER_ID])
            async with session_scope(self._session_factory) as session:
                principal = await load_principal(user_id, session)
                if not principal.is_active or principal.is_pending:
                    raise McpOAuthUserInactiveError()
                authorization = await get_authorization(
                    session, user_id, payload["client_id"]
                )
                check_authorization_usable(authorization, _issued_at(payload))
            granted = effective_scopes(
                authorization,
                resolve_requested_scopes(scopes, _payload_scopes(payload)),
            )
            token = _client_scopes.set(granted)
            try:
                return await super().exchange_refresh_token(
                    client, refresh_token, scopes
                )
            finally:
                _client_scopes.reset(token)
        except TokenError:
            raise
        except (BaseError, JoseError, httpx.HTTPError) as exc:
            message = exc.message if isinstance(exc, BaseError) else str(exc)
            logger.warning("MCP OAuth refresh refused: %s", message)
            raise TokenError("invalid_grant", message) from exc

    # --- Identity provider side ------------------------------------------

    def _build_upstream_authorize_url(
        self, txn_id: str, transaction: dict[str, Any]
    ) -> str:
        """Provider login URL: fixed scopes and a nonce, whatever the client asked.

        The nonce is required by ProConnect and harmless elsewhere. ProConnect
        reuses the session its browser cookie holds (12 h) without
        asking anything, and supports neither ``prompt=login`` nor ``max_age``
        to force a new login: a user who wants to connect an assistant with
        another account than the one of the browser session must log out of
        ProConnect first.
        """
        url = super()._build_upstream_authorize_url(txn_id, transaction)
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["scope"] = " ".join(self._provider.scopes)
        query["nonce"] = secrets.token_urlsafe(32)
        return urlunsplit(parts._replace(query=urlencode(query)))

    def _prepare_scopes_for_upstream_refresh(self, scopes: list[str]) -> list[str]:
        """Refresh with the login scopes, not with whatever the client stored."""
        return list(self._provider.scopes)

    def _translate_scopes_from_idp(self, scopes: list[str]) -> list[str]:
        """Keep the client's scopes: the provider's answer carries its login scopes.

        FastMCP takes the ``scope`` of the token response as what was granted
        (RFC 6749 §5.1), which holds for a provider that serves the same
        scopes as the client asked. Here the client asked ``lecture`` and
        ``ecriture`` while the provider was asked the login scopes: what the
        client was granted is what the surrounding exchange stored, and
        nothing outside an exchange.
        """
        granted = _client_scopes.get()
        return list(granted) if granted is not None else []

    async def _try_transparent_refresh(
        self, upstream_token_set: UpstreamTokenSet
    ) -> UpstreamTokenSet:
        """Refresh behind a call: the stored scopes are the client's."""
        token = _client_scopes.set(upstream_token_set.scope.split())
        try:
            return await super()._try_transparent_refresh(upstream_token_set)
        finally:
            _client_scopes.reset(token)

    async def _resolve_account(self, idp_tokens: dict[str, Any]) -> User:
        """The IPPER account behind provider tokens, refusing unknown and inactive ones.

        Unlike the application login, the connector never creates the account:
        that goes through the first login on IPPER.
        """
        async with httpx.AsyncClient(timeout=IDP_HTTP_TIMEOUT) as client:
            identite = await self._provider.fetch_identity(
                idp_tokens["access_token"], client
            )
        async with session_scope(self._session_factory) as session:
            user = await get_user_by_email(identite.email, session)
            # Without a SIRET from the provider, the one of the account applies,
            # as on a token refresh or a magic link login.
            siret = identite.siret or (user.proconnect_siret if user else None)
            organisme_exclu = await get_organisme_exclu(session, siret)
        if organisme_exclu is not None:
            logger.warning(
                "MCP OAuth login refused: SIREN %s is on the exclusion list",
                organisme_exclu.siren,
            )
            raise McpOAuthOrganismeExcluError()
        if user is None:
            logger.warning(
                "MCP OAuth login refused: no IPPER account for email %s",
                _email_fingerprint(identite.email),
            )
            raise McpOAuthUnknownUserError(identite.email)
        if not user.is_active or user.is_pending:
            logger.warning("MCP OAuth login refused: inactive account %s", user.id)
            raise McpOAuthUserInactiveError()
        return user

    async def _extract_upstream_claims(
        self, idp_tokens: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Name the IPPER account in the issued JWT.

        Called when a token is issued and when it is refreshed; the account was
        already checked in the callback for a login, this covers the refresh.
        :meth:`load_access_token` reloads the account from the claim.
        """
        user = await self._resolve_account(idp_tokens)
        return {UPSTREAM_CLAIM_USER_ID: str(user.id), "email": user.email}

    @asynccontextmanager
    async def _upstream_oauth_client(self) -> AsyncGenerator[AsyncOAuth2Client]:
        """FastMCP's provider client, checking the account after a login."""
        async with super()._upstream_oauth_client() as oauth_client:
            yield _AccountCheckedUpstreamClient(oauth_client, self._resolve_account)  # type: ignore[misc]

    async def _handle_idp_callback(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        """Provider callback: on a refused account, send the browser to IPPER.

        FastMCP answers its own error page when the code exchange fails; a
        refused account is not a failure of the exchange, the user gets the
        front login page with the reason, and the MCP client never receives a
        code (it reports a failed authentication on its side).
        """
        in_callback = _in_idp_callback.set(True)
        refusal = _callback_refusal.set(None)
        try:
            response = await super()._handle_idp_callback(request)
            redirect_code = _callback_refusal.get()
        finally:
            _callback_refusal.reset(refusal)
            _in_idp_callback.reset(in_callback)
        if redirect_code is None:
            return response
        return RedirectResponse(
            f"{self._front_login_url}?{MCP_LOGIN_ERROR_PARAM}={redirect_code}",
            status_code=302,
        )

    # --- IPPER side ------------------------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:  # type: ignore[override]
        """Validate the JWT as the proxy does, then load the IPPER account behind it.

        Fills the same claims as :class:`app.mcp.auth.McpKeyVerifier` so that
        the tools and the audit see one kind of principal, plus the name the
        OAuth client declared (shown in the audit as ``via Claude Code``).
        """
        access = await super().load_access_token(token)
        if access is None:
            return None
        # The validated token describes the provider side (its client_id is
        # IPPER's client at the provider, its scopes the login scopes); the MCP
        # client and the granted scopes are named by our own JWT.
        payload = self.jwt_issuer.verify_token(token)
        mcp_client_id = payload.get("client_id")
        upstream_claims = (access.claims or {}).get("upstream_claims") or {}
        user_id = upstream_claims.get(UPSTREAM_CLAIM_USER_ID)
        if not user_id or not mcp_client_id:
            logger.warning("MCP OAuth token without an account or client claim refused")
            return None
        try:
            async with session_scope(self._session_factory) as session:
                principal = await load_principal(UUID(user_id), session)
                if not principal.is_active or principal.is_pending:
                    raise McpOAuthUserInactiveError()
                authorization = await get_authorization(
                    session, UUID(user_id), mcp_client_id
                )
                check_authorization_usable(authorization, _issued_at(payload))
                await touch_last_used_at(session, authorization)
        except BaseError as exc:
            logger.warning("MCP OAuth token refused: %s", exc.message)
            return None
        claims = dict(access.claims or {})
        claims[CLAIM_USER] = principal.model_dump(mode="json")
        claims[CLAIM_OAUTH_CLIENT_ID] = mcp_client_id
        claims[CLAIM_OAUTH_CLIENT_NAME] = authorization.client_name
        return access.model_copy(
            update={
                "claims": claims,
                "scopes": effective_scopes(authorization, _payload_scopes(payload)),
            }
        )


def _payload_scopes(payload: dict[str, Any]) -> list[str]:
    """The scopes an issued JWT carries (space-separated ``scope`` claim)."""
    return str(payload.get("scope") or "").split()


def _issued_at(payload: dict[str, Any]) -> datetime | None:
    """When an issued JWT was minted (``iat`` claim)."""
    issued = payload.get("iat")
    return datetime.fromtimestamp(int(issued), UTC) if issued is not None else None


def _email_fingerprint(email: str) -> str:
    """A stable, non-reversible handle on an email for the logs."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:12]


# The connector name a client stores the server under. It names the environment so
# that one person can connect several of them side by side, and says ``oauth`` so
# that it never collides with the key connectors the team declares by hand.
MCP_CONNECTOR_NAME_BASE = "ipper"
MCP_CONNECTOR_NAME_SUFFIX = "oauth"
MCP_CONNECTOR_UNLABELLED_ENVIRONMENTS = frozenset({"ademe-production"})


def mcp_connector_name(environment: str) -> str:
    """``ipper-oauth`` in production, ``ipper-<environment>-oauth`` elsewhere."""
    if environment in MCP_CONNECTOR_UNLABELLED_ENVIRONMENTS:
        return f"{MCP_CONNECTOR_NAME_BASE}-{MCP_CONNECTOR_NAME_SUFFIX}"
    return f"{MCP_CONNECTOR_NAME_BASE}-{environment}-{MCP_CONNECTOR_NAME_SUFFIX}"


def mcp_public_url() -> str:
    """The URL of the MCP endpoint as the clients reach it (the connector URL).

    The public origin is ``MCP_OAUTH_PUBLIC_URL`` when set (local stack, API on
    its own port), ``FRONT_URL`` otherwise (front and ``/api`` on one host).
    """
    settings = get_settings()
    origin = get_mcp_settings().oauth_public_url or settings.front_url
    return f"{origin.rstrip('/')}{settings.api_prefix}{MCP_PATH_SUFFIX}"


def build_oauth_proxy(mcp_path: str, scopes: list[str]) -> IpperOAuthProxy:
    """The OAuth server of the MCP endpoint served at ``mcp_path``, from the settings."""
    mcp_settings = get_mcp_settings()
    crypto = get_cryptography_settings()
    return IpperOAuthProxy(
        mcp_path=mcp_path,
        public_origin=mcp_settings.oauth_public_url or get_settings().front_url,
        provider=get_identity_provider(),
        secret_key=crypto.secret_key,
        refresh_token_duration_minutes=crypto.refresh_token_duration,
        front_url=get_settings().front_url,
        scopes=scopes,
    )
