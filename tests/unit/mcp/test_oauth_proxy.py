"""The overrides of the OAuth proxy, with FastMCP and the database simulated.

The proxy is built without its constructor (it fetches the provider
discovery document); ``super()`` calls are patched on ``OIDCProxy``.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastmcp.server.auth import AccessToken
from joserfc.errors import JoseError
from mcp.server.auth.provider import RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
import pytest

from app.exceptions.mcp_oauth import (
    McpOAuthOrganismeExcluError,
    McpOAuthUnknownUserError,
)
from app.mcp import oauth as oauth_module
from app.mcp.auth import CLAIM_OAUTH_CLIENT_NAME, CLAIM_USER
from app.mcp.oauth import (
    UPSTREAM_CLAIM_USER_ID,
    IpperOAuthProxy,
    OIDCProxy,
    _client_scopes,
)
from app.services.identity_provider import Identite


USER_ID = uuid4()
CLIENT_ID = "https://claude.ai/oauth/claude-code-client-metadata"
NOW = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)


def _payload(**overrides) -> dict:
    """Our own JWT as the proxy decodes it."""
    return {
        "client_id": CLIENT_ID,
        "scope": "lecture ecriture",
        "iat": int(NOW.timestamp()),
        "upstream_claims": {UPSTREAM_CLAIM_USER_ID: str(USER_ID)},
    } | overrides


def _authorization(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        **(
            {
                "client_name": "Claude Code",
                "scopes": ["lecture", "ecriture"],
                "revoked_at": None,
                "reauthorized_at": None,
            }
            | overrides
        )
    )


def _principal(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        **(
            {
                "is_active": True,
                "is_pending": False,
                "model_dump": lambda mode="json": {"id": str(USER_ID)},
            }
            | overrides
        )
    )


@asynccontextmanager
async def _no_session(_factory):
    yield None


@pytest.fixture
def proxy(monkeypatch) -> IpperOAuthProxy:
    """A proxy whose database and FastMCP sides are simulated."""
    instance = IpperOAuthProxy.__new__(IpperOAuthProxy)
    instance._session_factory = None
    instance._jwt_issuer = SimpleNamespace(verify_token=lambda token, **kw: _payload())
    monkeypatch.setattr(oauth_module, "session_scope", _no_session)
    monkeypatch.setattr(oauth_module, "touch_last_used_at", AsyncMock())
    monkeypatch.setattr(
        oauth_module, "load_principal", AsyncMock(return_value=_principal())
    )
    monkeypatch.setattr(
        oauth_module, "get_authorization", AsyncMock(return_value=_authorization())
    )
    monkeypatch.setattr(
        OIDCProxy,
        "load_access_token",
        AsyncMock(
            return_value=AccessToken(
                token="jwt",
                client_id="proconnect-client",
                scopes=["openid", "email"],
                claims={"upstream_claims": {UPSTREAM_CLAIM_USER_ID: str(USER_ID)}},
            )
        ),
    )
    return instance


class TestLoadAccessToken:
    @pytest.mark.asyncio
    async def test_a_valid_token_names_the_account_and_carries_the_granted_scopes(
        self, proxy
    ):
        # GIVEN a token of an active authorization
        # WHEN it is loaded
        access = await proxy.load_access_token("jwt")

        # THEN the principal and the client are in the claims, the scopes are ours
        assert access is not None
        assert access.claims[CLAIM_USER] == {"id": str(USER_ID)}
        assert access.claims[CLAIM_OAUTH_CLIENT_NAME] == "Claude Code"
        assert access.scopes == ["lecture", "ecriture"]

    @pytest.mark.asyncio
    async def test_a_revoked_authorization_refuses_the_token(self, proxy, monkeypatch):
        # GIVEN a revoked authorization
        monkeypatch.setattr(
            oauth_module,
            "get_authorization",
            AsyncMock(return_value=_authorization(revoked_at=NOW)),
        )
        # WHEN its token is loaded
        # THEN it is refused
        assert await proxy.load_access_token("jwt") is None

    @pytest.mark.asyncio
    async def test_an_inactive_account_refuses_the_token(self, proxy, monkeypatch):
        # GIVEN a deactivated account
        monkeypatch.setattr(
            oauth_module,
            "load_principal",
            AsyncMock(return_value=_principal(is_active=False)),
        )
        # WHEN its token is loaded
        # THEN it is refused
        assert await proxy.load_access_token("jwt") is None

    @pytest.mark.asyncio
    async def test_a_token_issued_before_a_revocation_stays_refused_after_reauthorization(
        self, proxy, monkeypatch
    ):
        # GIVEN a client revoked then authorized again, after the token was issued
        monkeypatch.setattr(
            oauth_module,
            "get_authorization",
            AsyncMock(
                return_value=_authorization(reauthorized_at=NOW + timedelta(minutes=5))
            ),
        )
        # WHEN the old token is loaded
        # THEN it is refused, whatever the lifted revocation
        assert await proxy.load_access_token("jwt") is None

    @pytest.mark.asyncio
    async def test_the_scopes_of_the_token_are_narrowed_to_the_authorization(
        self, proxy, monkeypatch
    ):
        # GIVEN a token issued with ecriture, on a client since authorized read-only
        monkeypatch.setattr(
            oauth_module,
            "get_authorization",
            AsyncMock(return_value=_authorization(scopes=["lecture"])),
        )
        # WHEN the token is loaded
        access = await proxy.load_access_token("jwt")

        # THEN it has lost the write scope
        assert access is not None
        assert access.scopes == ["lecture"]


class TestExchangeRefreshToken:
    @pytest.fixture
    def client(self) -> OAuthClientInformationFull:
        return OAuthClientInformationFull(
            client_id=CLIENT_ID,
            client_name="Claude Code",
            redirect_uris=["http://localhost:1234/callback"],
        )

    @pytest.fixture
    def refresh_token(self) -> RefreshToken:
        return RefreshToken(
            token="refresh-jwt",
            client_id=CLIENT_ID,
            scopes=["lecture", "ecriture"],
            expires_at=None,
        )

    @pytest.fixture
    def super_refresh(self, monkeypatch) -> AsyncMock:
        """FastMCP's refresh, recording the scopes the exchange granted."""
        granted: list[list[str] | None] = []

        async def _refresh(self, client, refresh_token, scopes):
            granted.append(_client_scopes.get())
            return OAuthToken(access_token="new-jwt", token_type="Bearer")  # nosec B106

        mock = AsyncMock(side_effect=_refresh)
        mock.granted = granted
        monkeypatch.setattr(OIDCProxy, "exchange_refresh_token", _refresh)
        mock.granted = granted
        return mock

    @pytest.mark.asyncio
    async def test_a_refresh_cannot_widen_the_scopes(
        self, proxy, client, refresh_token, super_refresh
    ):
        # GIVEN a refresh token holding lecture and ecriture, on a client now read-only
        proxy._jwt_issuer = SimpleNamespace(
            verify_token=lambda token, **kw: _payload(scope="lecture ecriture")
        )
        oauth_module.get_authorization.return_value = _authorization(scopes=["lecture"])

        # WHEN the client asks for ecriture at the refresh
        await proxy.exchange_refresh_token(client, refresh_token, ["ecriture"])

        # THEN the exchange granted nothing beyond the authorization
        assert super_refresh.granted == [[]]

    @pytest.mark.asyncio
    async def test_a_refresh_keeps_the_granted_scopes_when_the_client_asks_nothing(
        self, proxy, client, refresh_token, super_refresh
    ):
        # GIVEN a refresh token holding both scopes on a client granted both
        # WHEN the client refreshes without asking for scopes
        await proxy.exchange_refresh_token(client, refresh_token, [])

        # THEN the exchange grants both again
        assert super_refresh.granted == [["lecture", "ecriture"]]

    @pytest.mark.asyncio
    async def test_a_deactivated_account_is_an_invalid_grant(
        self, proxy, client, refresh_token, super_refresh, monkeypatch
    ):
        # GIVEN a deactivated account
        monkeypatch.setattr(
            oauth_module,
            "load_principal",
            AsyncMock(return_value=_principal(is_active=False)),
        )
        # WHEN the client refreshes
        # THEN it gets the OAuth error that makes it authorize again, not a 500
        with pytest.raises(TokenError) as error:
            await proxy.exchange_refresh_token(client, refresh_token, [])
        assert error.value.error == "invalid_grant"
        assert super_refresh.granted == []

    @pytest.mark.asyncio
    async def test_a_revoked_authorization_is_an_invalid_grant(
        self, proxy, client, refresh_token, super_refresh, monkeypatch
    ):
        # GIVEN a revoked authorization
        monkeypatch.setattr(
            oauth_module,
            "get_authorization",
            AsyncMock(return_value=_authorization(revoked_at=NOW)),
        )
        # WHEN the client refreshes
        # THEN invalid_grant
        with pytest.raises(TokenError) as error:
            await proxy.exchange_refresh_token(client, refresh_token, [])
        assert error.value.error == "invalid_grant"

    @pytest.mark.asyncio
    async def test_a_bad_refresh_token_is_an_invalid_grant(
        self, proxy, client, refresh_token, super_refresh
    ):
        # GIVEN a refresh token that does not verify
        def _refuse(token, **kw):
            raise JoseError("Token has expired")

        proxy._jwt_issuer = SimpleNamespace(verify_token=_refuse)

        # WHEN the client refreshes
        # THEN invalid_grant rather than a 500
        with pytest.raises(TokenError) as error:
            await proxy.exchange_refresh_token(client, refresh_token, [])
        assert error.value.error == "invalid_grant"


class TestRegisterClient:
    @pytest.mark.asyncio
    async def test_the_declared_name_is_bounded_at_registration(
        self, proxy, monkeypatch
    ):
        # GIVEN FastMCP's registration, recording what it receives
        received: list[OAuthClientInformationFull] = []

        async def _register(self, client_info):
            received.append(client_info)

        monkeypatch.setattr(OIDCProxy, "register_client", _register)
        client = OAuthClientInformationFull(
            client_id="dcr-client",
            client_name="  " + "x" * 300,
            redirect_uris=["http://localhost:1234/callback"],
        )

        # WHEN a client registers with an oversized name
        await proxy.register_client(client)

        # THEN the stored name fits a label
        assert received[0].client_name == "x" * 100


OIDC_SCOPES = ("openid", "email", "profile")


def _identite(**overrides) -> Identite:
    return Identite(
        **(
            {
                "sub": "kc-sub",
                "email": "agent@example.org",
                "prenom": "Camille",
                "nom": "Martin",
                "siret": None,
            }
            | overrides
        )
    )


@pytest.fixture
def provider() -> SimpleNamespace:
    """A generic OIDC provider as the identity provider of the environment."""
    return SimpleNamespace(
        scopes=OIDC_SCOPES,
        fetch_identity=AsyncMock(return_value=_identite()),
    )


class TestIdentityProviderSide:
    def test_the_upstream_login_asks_the_scopes_of_the_provider(
        self, proxy, provider, monkeypatch
    ):
        # GIVEN FastMCP's authorize URL, carrying the scopes the client asked
        proxy._provider = provider
        monkeypatch.setattr(
            OIDCProxy,
            "_build_upstream_authorize_url",
            lambda self, txn_id, transaction: (
                "http://idp.test/auth?client_id=ipper&scope=lecture+ecriture"
            ),
        )

        # WHEN the proxy builds the login URL of the provider
        url = proxy._build_upstream_authorize_url("txn", {})

        # THEN the provider is asked its own login scopes, with a nonce
        query = parse_qs(urlsplit(url).query)
        assert query["scope"] == ["openid email profile"]
        assert query["nonce"][0]
        assert query["client_id"] == ["ipper"]

    def test_a_refresh_asks_the_scopes_of_the_provider(self, proxy, provider):
        # GIVEN a proxy on a generic OIDC provider
        proxy._provider = provider

        # WHEN the scopes of an upstream refresh are prepared
        # THEN they are the provider's login scopes, not the client's
        assert proxy._prepare_scopes_for_upstream_refresh(["lecture"]) == list(
            OIDC_SCOPES
        )

    @pytest.mark.asyncio
    async def test_the_account_is_resolved_from_the_identity_of_the_provider(
        self, proxy, provider, monkeypatch
    ):
        # GIVEN an active IPPER account for the e-mail the provider returns
        proxy._provider = provider
        user = SimpleNamespace(
            id=USER_ID, is_active=True, is_pending=False, proconnect_siret=None
        )
        get_user = AsyncMock(return_value=user)
        get_exclu = AsyncMock(return_value=None)
        monkeypatch.setattr(oauth_module, "get_user_by_email", get_user)
        monkeypatch.setattr(oauth_module, "get_organisme_exclu", get_exclu)

        # WHEN the account behind the provider tokens is resolved
        resolved = await proxy._resolve_account(
            {"access_token": "at", "id_token": "idt"}
        )

        # THEN the identity comes from the provider and the account is returned
        assert resolved is user
        assert provider.fetch_identity.await_args.args[0] == "at"
        assert get_user.await_args.args[0] == "agent@example.org"
        assert get_exclu.await_args.args[1] is None

    @pytest.mark.asyncio
    async def test_without_siret_the_one_of_the_account_is_checked(
        self, proxy, provider, monkeypatch
    ):
        # GIVEN a provider sending no SIRET for an account whose stored SIRET
        # is on the exclusion list
        proxy._provider = provider
        user = SimpleNamespace(
            id=USER_ID,
            is_active=True,
            is_pending=False,
            proconnect_siret="38529030900454",
        )
        monkeypatch.setattr(
            oauth_module, "get_user_by_email", AsyncMock(return_value=user)
        )
        get_exclu = AsyncMock(return_value=SimpleNamespace(siren="385290309"))
        monkeypatch.setattr(oauth_module, "get_organisme_exclu", get_exclu)

        # WHEN the account is resolved
        # THEN the stored SIRET is checked and the connection refused
        with pytest.raises(McpOAuthOrganismeExcluError):
            await proxy._resolve_account({"access_token": "at", "id_token": "idt"})
        assert get_exclu.await_args.args[1] == "38529030900454"

    @pytest.mark.asyncio
    async def test_an_unknown_email_is_refused(self, proxy, provider, monkeypatch):
        # GIVEN no IPPER account for the e-mail the provider returns
        proxy._provider = provider
        monkeypatch.setattr(
            oauth_module, "get_user_by_email", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(
            oauth_module, "get_organisme_exclu", AsyncMock(return_value=None)
        )

        # WHEN the account is resolved
        # THEN the connector refuses it: it never creates accounts
        with pytest.raises(McpOAuthUnknownUserError):
            await proxy._resolve_account({"access_token": "at", "id_token": "idt"})
