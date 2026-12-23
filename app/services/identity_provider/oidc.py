"""OpenID Connect adapter of the identity provider port.

Works with any provider that publishes a discovery document: ProConnect on the
deployed environments, the Keycloak of the compose stack in local, or the
provider of an organisation deploying IPPER. Everything comes from the
discovery document (endpoints, issuer, keys, accepted algorithms) and the
claim names are settings (``OIDC_CLAIM_*``). A signed userinfo answer
(``application/jwt``, as ProConnect sends it) is verified like the ID token.

Login matches accounts by e-mail, so an ``email_verified`` claim set to false
is refused: a provider letting anyone register an unverified address must
not open someone else's account.
"""

import asyncio
import hmac
import logging
import secrets
import time
from urllib.parse import quote, urlencode

from authlib.oidc.core.util import create_half_hash
import httpx
import jwt
from jwt.exceptions import PyJWTError
from starlette.status import HTTP_200_OK

from app.core.settings import OidcSettings
from app.enums.login_methode import LoginMethodeEnum
from app.exceptions.auth import (
    IdentityProviderIdTokenInvalidError,
    IdentityProviderTokenRequestError,
    IdentityProviderUnavailableError,
    IdentityProviderUserInfoInvalidError,
)
from app.services.identity_provider.base import ConnexionIdp, Identite


logger = logging.getLogger(__name__)

# Discovery document and keys rotate rarely: refetched hourly, and at once
# when a token is signed with an unknown key.
METADATA_TTL_SECONDS = 3600
# Asymmetric algorithms only: an HMAC-signed token would be checked with the
# client secret, which the provider is not the only one to know.
DEFAULT_SIGNING_ALGORITHMS = ("RS256",)
ASYMMETRIC_ALGORITHM_PREFIXES = ("RS", "PS", "ES", "Ed")
JWT_CONTENT_TYPE = "application/jwt"
HTTP_TIMEOUT_SECONDS = 10


# Endpoints IPPER reads in the discovery document; a document missing one is
# treated as an unavailable provider.
REQUIRED_DISCOVERY_FIELDS = (
    "issuer",
    "authorization_endpoint",
    "token_endpoint",
    "userinfo_endpoint",
    "jwks_uri",
)


async def get_provider_json(client: httpx.AsyncClient, url: str) -> dict:
    """GET a JSON object from the provider; any unusable answer is an outage."""
    try:
        response = await client.get(url, timeout=HTTP_TIMEOUT_SECONDS)
    except httpx.TransportError as e:
        logger.error("Identity provider unreachable (%s): %s", url, e)
        raise IdentityProviderUnavailableError() from e
    if response.status_code != HTTP_200_OK:
        logger.error("Identity provider answered %s on %s", response.status_code, url)
        raise IdentityProviderUnavailableError()
    try:
        document = response.json()
    except ValueError as e:
        logger.error("Identity provider answered non-JSON content on %s", url)
        raise IdentityProviderUnavailableError() from e
    if not isinstance(document, dict):
        logger.error("Identity provider answered a non-object JSON on %s", url)
        raise IdentityProviderUnavailableError()
    return document


class OidcMetadata:
    """Cached discovery document and JWKS of the provider.

    The discovery document alone serves the browser-facing endpoints
    (``/config``, logout): when its refresh fails, the previous document is
    kept so a short provider outage does not break them. The keys are fetched
    only to verify a signature, and refetched once for an unknown key id.
    """

    def __init__(self, discovery_url: str, ttl_seconds: int = METADATA_TTL_SECONDS):
        self._discovery_url = discovery_url
        self._ttl = ttl_seconds
        self._lock = asyncio.Lock()
        self._configuration: dict | None = None
        self._configuration_fetched_at = 0.0
        self._jwks: dict | None = None
        self._jwks_fetched_at = 0.0

    def _is_fresh(self, fetched_at: float) -> bool:
        return time.monotonic() - fetched_at < self._ttl

    async def _configuration_locked(self, client: httpx.AsyncClient) -> dict:
        if self._configuration is not None and self._is_fresh(
            self._configuration_fetched_at
        ):
            return self._configuration
        try:
            configuration = await get_provider_json(client, self._discovery_url)
            missing = [f for f in REQUIRED_DISCOVERY_FIELDS if not configuration.get(f)]
            if missing:
                logger.error("Discovery document without %s", ", ".join(missing))
                raise IdentityProviderUnavailableError()
        except IdentityProviderUnavailableError:
            if self._configuration is None:
                raise
            logger.warning("Discovery refresh failed: previous document kept")
            return self._configuration
        self._configuration = configuration
        self._configuration_fetched_at = time.monotonic()
        return configuration

    async def configuration(self, client: httpx.AsyncClient) -> dict:
        async with self._lock:
            return await self._configuration_locked(client)

    async def _refresh_jwks(self, client: httpx.AsyncClient) -> None:
        configuration = await self._configuration_locked(client)
        self._jwks = await get_provider_json(client, configuration["jwks_uri"])
        self._jwks_fetched_at = time.monotonic()

    async def signing_key(self, client: httpx.AsyncClient, kid: str | None) -> dict:
        """JWK of ``kid``, refetching the keys once when it is unknown."""
        async with self._lock:
            refreshed = False
            if self._jwks is None or not self._is_fresh(self._jwks_fetched_at):
                await self._refresh_jwks(client)
                refreshed = True
            key = _find_key(self._jwks, kid)
            if key is None and not refreshed:
                await self._refresh_jwks(client)
                key = _find_key(self._jwks, kid)
        if key is None:
            raise IdentityProviderIdTokenInvalidError(error=f"unknown key id {kid!r}")
        return key


def _find_key(jwks: dict | None, kid: str | None) -> dict | None:
    """Signing key of ``kid``; without ``kid``, the only signing key if unique."""
    keys = (jwks or {}).get("keys", [])
    signing_keys = [
        key for key in keys if isinstance(key, dict) and key.get("use") in (None, "sig")
    ]
    if kid is None:
        return signing_keys[0] if len(signing_keys) == 1 else None
    return next((key for key in signing_keys if key.get("kid") == kid), None)


class OidcIdentityProvider:
    """Any OpenID Connect provider described by a discovery document."""

    methode = LoginMethodeEnum.oidc

    def __init__(self, settings: OidcSettings):
        self.settings = settings
        self.metadata = OidcMetadata(settings.discovery_url)

    @property
    def provider_name(self) -> str:
        return self.settings.provider_name

    @property
    def client_id(self) -> str:
        return self.settings.client_id

    @property
    def scopes(self) -> tuple[str, ...]:
        return tuple(self.settings.scopes.split())

    @property
    def client_secret(self) -> str:
        return self.settings.client_secret

    @property
    def discovery_url(self) -> str:
        return self.settings.discovery_url

    @property
    def token_endpoint_auth_method(self) -> str:
        return self.settings.token_auth_method

    async def authorization_url(self, client: httpx.AsyncClient) -> str:
        configuration = await self.metadata.configuration(client)
        return configuration["authorization_endpoint"]

    async def authenticate(
        self,
        code: str,
        nonce: str,
        redirect_uri: str,
        client: httpx.AsyncClient,
    ) -> ConnexionIdp:
        tokens = await self._exchange_code(code, redirect_uri, client)
        access_token = tokens.get("access_token")
        id_token = tokens.get("id_token")
        if not access_token or not id_token:
            raise IdentityProviderTokenRequestError()
        claims = await self.verify_id_token(id_token, nonce, access_token, client)
        identite = await self.fetch_identity(access_token, client)
        if identite.sub != claims.get("sub"):
            raise IdentityProviderUserInfoInvalidError(
                error="the userinfo subject differs from the ID token subject"
            )
        return ConnexionIdp(
            identite=identite,
            id_token=id_token,
            refresh_token=tokens.get("refresh_token"),
        )

    async def _exchange_code(
        self, code: str, redirect_uri: str, client: httpx.AsyncClient
    ) -> dict:
        configuration = await self.metadata.configuration(client)
        token_url = configuration["token_endpoint"]
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }
        auth = None
        if self.settings.token_auth_method == "client_secret_basic":
            # RFC 6749 §2.3.1: both values are form-urlencoded before Basic.
            auth = httpx.BasicAuth(
                quote(self.settings.client_id, safe=""),
                quote(self.settings.client_secret, safe=""),
            )
        else:
            data["client_id"] = self.settings.client_id
            data["client_secret"] = self.settings.client_secret
        try:
            response = await client.post(
                token_url, data=data, auth=auth, timeout=HTTP_TIMEOUT_SECONDS
            )
        except httpx.TransportError as e:
            logger.error("Identity provider unreachable (%s): %s", token_url, e)
            raise IdentityProviderUnavailableError() from e
        if response.status_code != HTTP_200_OK:
            logger.warning(
                "Identity provider refused the code: %s %s",
                response.status_code,
                response.text[:200],
            )
            raise IdentityProviderTokenRequestError()
        try:
            tokens = response.json()
        except ValueError as e:
            raise IdentityProviderTokenRequestError() from e
        if not isinstance(tokens, dict):
            raise IdentityProviderTokenRequestError()
        return tokens

    @staticmethod
    def _allowed_algorithms(configuration: dict, field: str) -> list[str]:
        advertised = configuration.get(field) or configuration.get(
            "id_token_signing_alg_values_supported", DEFAULT_SIGNING_ALGORITHMS
        )
        return [
            alg
            for alg in advertised
            if isinstance(alg, str) and alg.startswith(ASYMMETRIC_ALGORITHM_PREFIXES)
        ]

    async def _decode(
        self,
        token: str,
        client: httpx.AsyncClient,
        *,
        algorithms_field: str,
        required_claims: tuple[str, ...],
        strict_issuer_and_audience: bool,
    ) -> tuple[dict, str]:
        """Verify a JWT of the provider: signature, and the claims it must carry.

        An ID token must carry the issuer and the audience (checked by PyJWT);
        a signed userinfo answer may omit them (OIDC Core §5.3.2): they are
        checked only when present.
        """
        configuration = await self.metadata.configuration(client)
        try:
            header = jwt.get_unverified_header(token)
            alg = header.get("alg", "")
            if alg not in self._allowed_algorithms(configuration, algorithms_field):
                raise IdentityProviderIdTokenInvalidError(
                    error=f"signing algorithm {alg!r} not accepted"
                )
            key = await self.metadata.signing_key(client, header.get("kid"))
            claims = jwt.decode(
                token,
                key=jwt.PyJWK.from_dict(key, algorithm=alg),
                algorithms=[alg],
                audience=self.settings.client_id
                if strict_issuer_and_audience
                else None,
                issuer=configuration["issuer"] if strict_issuer_and_audience else None,
                options={
                    "require": list(required_claims),
                    "verify_aud": strict_issuer_and_audience,
                },
            )
        except PyJWTError as e:
            raise IdentityProviderIdTokenInvalidError(error=str(e)) from e
        if not strict_issuer_and_audience:
            self._check_optional_issuer_and_audience(claims, configuration)
        return claims, alg

    def _check_optional_issuer_and_audience(
        self, claims: dict, configuration: dict
    ) -> None:
        if "iss" in claims and claims["iss"] != configuration["issuer"]:
            raise IdentityProviderIdTokenInvalidError(error="invalid issuer")
        if "aud" in claims:
            audience = claims["aud"]
            audiences = audience if isinstance(audience, list) else [audience]
            if self.settings.client_id not in audiences:
                raise IdentityProviderIdTokenInvalidError(error="invalid audience")

    async def verify_id_token(
        self,
        id_token: str,
        expected_nonce: str,
        access_token: str,
        client: httpx.AsyncClient,
    ) -> dict:
        """OIDC Core §3.1.3.7 checks, plus ``at_hash`` when present."""
        claims, alg = await self._decode(
            id_token,
            client,
            algorithms_field="id_token_signing_alg_values_supported",
            required_claims=("exp", "iat", "sub"),
            strict_issuer_and_audience=True,
        )
        at_hash = claims.get("at_hash")
        if at_hash is not None:
            expected = create_half_hash(access_token, alg)
            if (
                not isinstance(at_hash, str)
                or expected is None
                or not hmac.compare_digest(at_hash.encode(), expected)
            ):
                raise IdentityProviderIdTokenInvalidError(
                    error="at_hash does not match the access token"
                )
        token_nonce = claims.get("nonce")
        if (
            not expected_nonce
            or not isinstance(token_nonce, str)
            or not hmac.compare_digest(token_nonce.encode(), expected_nonce.encode())
        ):
            raise IdentityProviderIdTokenInvalidError(error="nonce mismatch")
        return claims

    async def fetch_identity(
        self, access_token: str, client: httpx.AsyncClient
    ) -> Identite:
        configuration = await self.metadata.configuration(client)
        userinfo_url = configuration["userinfo_endpoint"]
        try:
            response = await client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=HTTP_TIMEOUT_SECONDS,
            )
        except httpx.TransportError as e:
            logger.error("Identity provider unreachable (%s): %s", userinfo_url, e)
            raise IdentityProviderUnavailableError() from e
        if response.status_code != HTTP_200_OK:
            raise IdentityProviderUserInfoInvalidError(
                error=f"userinfo answered {response.status_code}"
            )
        content_type = response.headers.get("content-type", "").lower()
        if content_type.startswith(JWT_CONTENT_TYPE):
            try:
                claims, _ = await self._decode(
                    response.text,
                    client,
                    algorithms_field="userinfo_signing_alg_values_supported",
                    required_claims=("sub",),
                    strict_issuer_and_audience=False,
                )
            except IdentityProviderIdTokenInvalidError as e:
                raise IdentityProviderUserInfoInvalidError(error=e.message) from e
        else:
            try:
                claims = response.json()
            except ValueError as e:
                raise IdentityProviderUserInfoInvalidError(
                    error="userinfo is not JSON"
                ) from e
            if not isinstance(claims, dict):
                raise IdentityProviderUserInfoInvalidError(
                    error="userinfo is not a JSON object"
                )
        return self._identite(claims)

    def _identite(self, claims: dict) -> Identite:
        sub = claims.get("sub")
        email = claims.get("email")
        if not sub or not email:
            raise IdentityProviderUserInfoInvalidError(error="sub or email missing")
        if claims.get("email_verified") is False:
            raise IdentityProviderUserInfoInvalidError(error="email not verified")
        siret = None
        if self.settings.claim_siret:
            raw_siret = claims.get(self.settings.claim_siret)
            siret = str(raw_siret).strip() or None if raw_siret is not None else None
        return Identite(
            sub=str(sub),
            email=str(email),
            prenom=str(claims.get(self.settings.claim_prenom) or ""),
            nom=str(claims.get(self.settings.claim_nom) or ""),
            siret=siret,
        )

    async def logout_url(
        self,
        id_token: str,
        post_logout_redirect_uri: str,
        client: httpx.AsyncClient,
    ) -> str | None:
        configuration = await self.metadata.configuration(client)
        end_session = configuration.get("end_session_endpoint")
        if not end_session:
            return None
        params = {
            "id_token_hint": id_token,
            "client_id": self.settings.client_id,
            "post_logout_redirect_uri": post_logout_redirect_uri,
            "state": secrets.token_urlsafe(32),
        }
        return f"{end_session}?{urlencode(params)}"
