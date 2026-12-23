import json
import time
from urllib.parse import parse_qs, urlsplit

from authlib.oidc.core.util import create_half_hash
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest

from app.core.settings import OidcSettings
from app.enums.login_methode import LoginMethodeEnum
from app.exceptions.auth import (
    IdentityProviderIdTokenInvalidError,
    IdentityProviderTokenRequestError,
    IdentityProviderUnavailableError,
    IdentityProviderUserInfoInvalidError,
)
from app.services.identity_provider import Identite
from app.services.identity_provider.oidc import OidcIdentityProvider


ISSUER = "http://localhost:8180/realms/ipper"
BACKCHANNEL = "http://keycloak:8080/realms/ipper/protocol/openid-connect"
DISCOVERY_URL = "http://keycloak:8080/realms/ipper/.well-known/openid-configuration"
CLIENT_ID = "ipper"
KID = "kid-1"
NONCE = "nonce-value"
ACCESS_TOKEN = "access-token-value"  # pragma: allowlist secret
REDIRECT_URI = "http://localhost:4230/authorize"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_JWK = {
    **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key())),
    "kid": KID,
    "alg": "RS256",
    "use": "sig",
}


def sign(claims: dict, *, kid: str = KID, alg: str = "RS256", key=PRIVATE_KEY) -> str:
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


def id_token(**overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "keycloak-sub",
        "iat": now,
        "exp": now + 300,
        "nonce": NONCE,
        "at_hash": create_half_hash(ACCESS_TOKEN, "RS256").decode(),
    }
    claims.update(overrides)
    return sign({k: v for k, v in claims.items() if v is not None})


USERINFO = {
    "sub": "keycloak-sub",
    "email": "prive@example.org",
    "email_verified": True,
    "given_name": "Prive",
    "family_name": "Prestataire",
    "usual_name": "Prestataire",
    "siret": "99999999900010",
}


class FakeIdp:
    """Keycloak as the backend sees it: discovery, keys, token and userinfo."""

    def __init__(self):
        self.discovery = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
            "end_session_endpoint": f"{ISSUER}/protocol/openid-connect/logout",
            "token_endpoint": f"{BACKCHANNEL}/token",
            "userinfo_endpoint": f"{BACKCHANNEL}/userinfo",
            "jwks_uri": f"{BACKCHANNEL}/certs",
            "id_token_signing_alg_values_supported": ["RS256", "HS256"],
        }
        self.discovery_answer: httpx.Response | None = None
        self.jwks = {"keys": [PUBLIC_JWK]}
        self.token_status = 200
        self.id_token = id_token()
        self.userinfo: httpx.Response = httpx.Response(200, json=USERINFO)
        self.token_requests: list[httpx.Request] = []
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        if url == DISCOVERY_URL:
            return self.discovery_answer or httpx.Response(200, json=self.discovery)
        if url == self.discovery["jwks_uri"]:
            return httpx.Response(200, json=self.jwks)
        if url == self.discovery["token_endpoint"]:
            self.token_requests.append(request)
            if self.token_status != 200:
                return httpx.Response(
                    self.token_status, json={"error": "invalid_grant"}
                )
            return httpx.Response(
                200,
                json={
                    "access_token": ACCESS_TOKEN,
                    "id_token": self.id_token,
                    "refresh_token": "refresh-token",
                    "token_type": "Bearer",
                    "expires_in": 300,
                },
            )
        if url == self.discovery["userinfo_endpoint"]:
            return self.userinfo
        return httpx.Response(404)


def oidc_settings(**overrides) -> OidcSettings:
    values = {
        "provider_name": "Keycloak",
        "discovery_url": DISCOVERY_URL,
        "client_id": CLIENT_ID,
        "client_secret": "ipper-dev-secret",  # pragma: allowlist secret
        "scopes": "openid email profile given_name usual_name siret",
        "claim_nom": "usual_name",
        "claim_siret": "siret",
    }
    values.update(overrides)
    return OidcSettings(_env_file=None, **values)


@pytest.fixture
def idp():
    return FakeIdp()


@pytest.fixture
def client(idp):
    return httpx.AsyncClient(transport=httpx.MockTransport(idp.handler))


async def authenticate(client, settings=None):
    provider = OidcIdentityProvider(settings or oidc_settings())
    return await provider.authenticate("code", NONCE, REDIRECT_URI, client)


class TestAuthenticate:
    @pytest.mark.asyncio
    async def test_valid_login_returns_the_identity(self, idp, client):
        """GIVEN a code accepted by the provider and a valid signed ID token
        WHEN the adapter authenticates it
        THEN the identity is read with the configured claims and the tokens kept
        """
        connexion = await authenticate(client)

        assert connexion.identite == Identite(
            sub="keycloak-sub",
            email="prive@example.org",
            prenom="Prive",
            nom="Prestataire",
            siret="99999999900010",
        )
        assert connexion.id_token == idp.id_token
        assert connexion.refresh_token == "refresh-token"
        form = parse_qs(idp.token_requests[0].content.decode())
        assert form["redirect_uri"] == [REDIRECT_URI]
        assert form["client_id"] == [CLIENT_ID]
        assert form["client_secret"] == ["ipper-dev-secret"]

    @pytest.mark.asyncio
    async def test_client_secret_basic(self, idp, client):
        """GIVEN token_auth_method=client_secret_basic
        WHEN the code is exchanged
        THEN the credentials go in the Authorization header, not the form
        """
        await authenticate(
            client, oidc_settings(token_auth_method="client_secret_basic")
        )

        request = idp.token_requests[0]
        assert request.headers["authorization"].startswith("Basic ")
        assert "client_secret" not in parse_qs(request.content.decode())

    @pytest.mark.asyncio
    async def test_without_siret_claim(self, idp, client):
        """GIVEN a provider configured without SIRET claim
        WHEN the user logs in
        THEN the identity has no SIRET and the family name falls back to family_name
        """
        connexion = await authenticate(
            client, oidc_settings(claim_siret="", claim_nom="family_name")
        )

        assert connexion.identite.siret is None
        assert connexion.identite.nom == "Prestataire"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param(
                {"iss": "http://evil.example/realms/ipper"}, id="wrong-issuer"
            ),
            pytest.param({"aud": "other-client"}, id="wrong-audience"),
            pytest.param({"nonce": "other-nonce"}, id="wrong-nonce"),
            pytest.param({"nonce": None}, id="missing-nonce"),
            pytest.param({"exp": int(time.time()) - 60}, id="expired"),
            pytest.param({"at_hash": "AAAAAAAAAAAAAAAAAAAAAA"}, id="wrong-at-hash"),
        ],
    )
    async def test_invalid_id_token_is_refused(self, idp, client, overrides):
        """GIVEN an ID token failing one OIDC check
        WHEN the adapter authenticates the code
        THEN the login is refused
        """
        idp.id_token = id_token(**overrides)

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_hmac_signed_id_token_is_refused(self, idp, client):
        """GIVEN an ID token signed with HS256, even if the provider advertises it
        WHEN the adapter authenticates the code
        THEN the login is refused (symmetric algorithms are never accepted)
        """
        now = int(time.time())
        idp.id_token = sign(
            {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "iat": now, "exp": now + 60},
            alg="HS256",
            key="ipper-dev-secret-ipper-dev-secret",  # pragma: allowlist secret
        )

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_token_signed_by_another_key_is_refused(self, idp, client):
        """GIVEN an ID token signed by a key the provider does not publish, keys
        not cached yet
        WHEN the adapter authenticates the code
        THEN the keys are fetched once, not twice, and the login is refused
        """
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        idp.id_token = sign(
            {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "iat": now, "exp": now + 60},
            kid="unknown",
            key=other_key,
        )

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await authenticate(client)
        assert idp.calls.count(idp.discovery["jwks_uri"]) == 1

    @pytest.mark.asyncio
    async def test_unknown_key_refetches_cached_keys_once(self, idp, client):
        """GIVEN keys already cached, then a token signed with a new key id
        WHEN the adapter verifies it
        THEN the keys are refetched once before the token is refused
        """
        provider = OidcIdentityProvider(oidc_settings())
        await provider.authenticate("code", NONCE, REDIRECT_URI, client)
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        idp.id_token = sign(
            {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "iat": 1, "exp": 2**31},
            kid="rotated",
            key=other_key,
        )

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await provider.authenticate("code", NONCE, REDIRECT_URI, client)
        assert idp.calls.count(idp.discovery["jwks_uri"]) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "claims",
        [
            pytest.param({"nonce": None}, id="no-nonce-claim"),
            pytest.param({"nonce": 123}, id="non-string-nonce"),
            pytest.param({"at_hash": 42}, id="non-string-at-hash"),
        ],
    )
    async def test_malformed_nonce_or_at_hash_is_refused(self, idp, client, claims):
        """GIVEN an ID token without nonce, or with a non-string nonce or at_hash
        WHEN the adapter authenticates the code
        THEN the login is refused with an ID token error
        """
        idp.id_token = id_token(**claims)

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_empty_expected_nonce_never_matches(self, idp, client):
        """GIVEN an ID token without nonce and an empty nonce on the IPPER side
        WHEN the adapter authenticates the code
        THEN the login is refused (an empty nonce is no nonce)
        """
        idp.id_token = id_token(nonce=None)
        provider = OidcIdentityProvider(oidc_settings())

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await provider.authenticate("code", "", REDIRECT_URI, client)

    @pytest.mark.asyncio
    async def test_token_without_kid_needs_a_single_signing_key(self, idp, client):
        """GIVEN keys holding one signing key and one encryption key, and an ID
        token without kid
        WHEN the adapter authenticates the code
        THEN the only signing key verifies it
        """
        idp.jwks = {
            "keys": [
                {**PUBLIC_JWK, "kid": "enc", "use": "enc"},
                PUBLIC_JWK,
            ]
        }
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "keycloak-sub",
            "iat": now,
            "exp": now + 300,
            "nonce": NONCE,
        }
        idp.id_token = jwt.encode(claims, PRIVATE_KEY, algorithm="RS256")

        connexion = await authenticate(client)

        assert connexion.identite.sub == "keycloak-sub"

    @pytest.mark.asyncio
    async def test_token_without_kid_and_several_signing_keys_is_refused(
        self, idp, client
    ):
        """GIVEN two signing keys and an ID token without kid
        WHEN the adapter authenticates the code
        THEN no key is guessed and the login is refused
        """
        idp.jwks = {"keys": [PUBLIC_JWK, {**PUBLIC_JWK, "kid": "other"}]}
        now = int(time.time())
        idp.id_token = jwt.encode(
            {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "iat": now, "exp": now + 60},
            PRIVATE_KEY,
            algorithm="RS256",
        )

        with pytest.raises(IdentityProviderIdTokenInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_refused_code(self, idp, client):
        """GIVEN a code the provider refuses
        WHEN the adapter exchanges it
        THEN a token request error is raised
        """
        idp.token_status = 400

        with pytest.raises(IdentityProviderTokenRequestError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_unreachable_provider(self):
        """GIVEN a provider that cannot be reached
        WHEN the adapter needs its discovery document
        THEN an unavailability error is raised
        """

        def refuse(request):
            raise httpx.ConnectError("connection refused", request=request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))

        with pytest.raises(IdentityProviderUnavailableError):
            await authenticate(client)


class TestUserinfo:
    @pytest.mark.asyncio
    async def test_signed_userinfo_is_verified(self, idp, client):
        """GIVEN a provider answering the userinfo as a signed JWT
        WHEN the identity is fetched
        THEN the JWT is verified and its claims read
        """
        idp.userinfo = httpx.Response(
            200,
            content=sign({**USERINFO, "aud": CLIENT_ID, "iat": 1, "exp": 2**31}),
            headers={"content-type": "application/jwt"},
        )

        connexion = await authenticate(client)

        assert connexion.identite.email == "prive@example.org"

    @pytest.mark.asyncio
    async def test_signed_userinfo_without_exp_iat_nor_issuer_is_accepted(
        self, idp, client
    ):
        """GIVEN a signed userinfo JWT carrying neither exp, iat, iss nor aud
        (allowed by OIDC Core 5.3.2), with an upper-case content type
        WHEN the identity is fetched
        THEN it is accepted
        """
        idp.userinfo = httpx.Response(
            200,
            content=sign(USERINFO),
            headers={"content-type": "Application/JWT; charset=utf-8"},
        )

        connexion = await authenticate(client)

        assert connexion.identite.email == "prive@example.org"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "claims",
        [
            pytest.param({"iss": "https://elsewhere.example"}, id="other-issuer"),
            pytest.param({"aud": "another-client"}, id="other-audience"),
        ],
    )
    async def test_signed_userinfo_for_another_issuer_or_audience_is_refused(
        self, idp, client, claims
    ):
        """GIVEN a signed userinfo JWT naming another issuer or audience
        WHEN the identity is fetched
        THEN the login is refused
        """
        idp.userinfo = httpx.Response(
            200,
            content=sign({**USERINFO, **claims}),
            headers={"content-type": "application/jwt"},
        )

        with pytest.raises(IdentityProviderUserInfoInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    async def test_siret_is_stripped(self, idp, client):
        """GIVEN a SIRET claim surrounded by spaces
        WHEN the identity is read
        THEN the SIRET is stripped, and a blank one counts as none
        """
        idp.userinfo = httpx.Response(
            200, json={**USERINFO, "siret": " 21940080100012 "}
        )
        assert (await authenticate(client)).identite.siret == "21940080100012"

        idp.userinfo = httpx.Response(200, json={**USERINFO, "siret": "   "})
        assert (await authenticate(client)).identite.siret is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(httpx.Response(200, text="<html>oops</html>"), id="html"),
            pytest.param(httpx.Response(200, json=["not", "an", "object"]), id="list"),
        ],
    )
    async def test_non_json_userinfo_is_refused(self, idp, client, answer):
        """GIVEN a userinfo answer that is not a JSON object
        WHEN the identity is fetched
        THEN a userinfo error is raised, not a server error
        """
        idp.userinfo = answer

        with pytest.raises(IdentityProviderUserInfoInvalidError):
            await authenticate(client)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "userinfo",
        [
            pytest.param({**USERINFO, "email_verified": False}, id="unverified-email"),
            pytest.param({**USERINFO, "email": None}, id="no-email"),
            pytest.param({**USERINFO, "sub": "someone-else"}, id="other-subject"),
        ],
    )
    async def test_unusable_userinfo_is_refused(self, idp, client, userinfo):
        """GIVEN a userinfo answer without verified e-mail or for another subject
        WHEN the user logs in
        THEN the login is refused
        """
        idp.userinfo = httpx.Response(200, json=userinfo)

        with pytest.raises(IdentityProviderUserInfoInvalidError):
            await authenticate(client)


class TestPublicValues:
    @pytest.mark.asyncio
    async def test_values_served_to_the_front(self, client):
        """GIVEN the discovery document of the provider
        WHEN the front configuration is built
        THEN the browser authorize endpoint, client id, scopes and name are exposed
        """
        provider = OidcIdentityProvider(oidc_settings())

        assert await provider.authorization_url(client) == (
            f"{ISSUER}/protocol/openid-connect/auth"
        )
        assert provider.client_id == CLIENT_ID
        assert provider.scopes == (
            "openid",
            "email",
            "profile",
            "given_name",
            "usual_name",
            "siret",
        )
        assert provider.provider_name == "Keycloak"
        assert provider.methode == LoginMethodeEnum.oidc

    @pytest.mark.asyncio
    async def test_discovery_is_cached(self, idp, client):
        """GIVEN two calls needing the discovery document
        WHEN they run within the cache lifetime
        THEN the document is fetched once
        """
        provider = OidcIdentityProvider(oidc_settings())

        await provider.authorization_url(client)
        await provider.authorization_url(client)

        assert idp.calls.count(DISCOVERY_URL) == 1


class TestDiscoveryResilience:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(httpx.Response(200, text="<html>proxy</html>"), id="html"),
            pytest.param(httpx.Response(200, json={"issuer": ISSUER}), id="incomplete"),
            pytest.param(httpx.Response(502), id="bad-gateway"),
        ],
    )
    async def test_unusable_discovery_is_an_outage(self, idp, client, answer):
        """GIVEN a discovery answer that is not a usable document, nothing cached
        WHEN the front configuration is built
        THEN the provider is reported unavailable, not a server error
        """
        idp.discovery_answer = answer
        provider = OidcIdentityProvider(oidc_settings())

        with pytest.raises(IdentityProviderUnavailableError):
            await provider.authorization_url(client)

    @pytest.mark.asyncio
    async def test_previous_discovery_is_kept_during_an_outage(self, idp, client):
        """GIVEN a discovery document cached, then expired while the provider is down
        WHEN the front configuration is built again
        THEN the previous document is served and the keys are not fetched
        """
        provider = OidcIdentityProvider(oidc_settings())
        await provider.authorization_url(client)
        provider.metadata._configuration_fetched_at -= 2 * 3600
        idp.discovery_answer = httpx.Response(503)

        url = await provider.authorization_url(client)

        assert url == f"{ISSUER}/protocol/openid-connect/auth"
        assert idp.calls.count(DISCOVERY_URL) == 2
        assert idp.discovery["jwks_uri"] not in idp.calls


class TestLogout:
    @pytest.mark.asyncio
    async def test_logout_url_targets_end_session(self, client):
        """GIVEN a provider publishing an end_session_endpoint
        WHEN the logout URL is built
        THEN it carries the hint, the client id, the redirect and a state
        """
        provider = OidcIdentityProvider(oidc_settings())

        url = await provider.logout_url("idt", "http://localhost:4230/logout", client)

        parts = urlsplit(url)
        params = parse_qs(parts.query)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
            f"{ISSUER}/protocol/openid-connect/logout"
        )
        assert params["id_token_hint"] == ["idt"]
        assert params["client_id"] == [CLIENT_ID]
        assert params["post_logout_redirect_uri"] == ["http://localhost:4230/logout"]
        assert params["state"][0]

    @pytest.mark.asyncio
    async def test_no_end_session_endpoint(self, idp, client):
        """GIVEN a provider without end_session_endpoint
        WHEN the logout URL is built
        THEN there is none (the front goes to its own login page)
        """
        del idp.discovery["end_session_endpoint"]
        provider = OidcIdentityProvider(oidc_settings())

        assert await provider.logout_url("idt", "http://x/logout", client) is None
