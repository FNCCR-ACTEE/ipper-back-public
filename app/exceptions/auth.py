"""Authentication and identity provider error classes."""

from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    ACCESS_TOKEN_MISSING_OR_INVALID,
    ID_USER_MANQUANT,
    IDP_ID_TOKEN_INVALID_MSG,
    IDP_TOKEN_REQUEST_FAILED_MSG,
    IDP_UNAVAILABLE_MSG,
    IDP_USERINFO_INVALID_MSG,
    INVALID_JWT_TOKEN_DECODE,
    MAGIC_LINK_INVALIDE,
    ORGANISME_EXCLU,
    REFRESH_TOKEN_EXPIRED,
    REFRESH_TOKEN_INVALID,
    SESSION_REVOKED,
)


# Identity provider errors


class IdentityProviderUnavailableError(BaseError):
    """The identity provider could not be reached."""

    def __init__(self):
        super().__init__(
            name="IdentityProviderUnavailableError",
            message=IDP_UNAVAILABLE_MSG,
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class IdentityProviderTokenRequestError(BaseError):
    """The identity provider refused the authorization code."""

    def __init__(self):
        super().__init__(
            name="IdentityProviderTokenRequestError",
            message=IDP_TOKEN_REQUEST_FAILED_MSG,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class IdentityProviderIdTokenInvalidError(BaseError):
    """The ID token of the identity provider failed a check (signature,
    issuer, audience, expiry, nonce, at_hash)."""

    def __init__(self, error: str):
        super().__init__(
            name="IdentityProviderIdTokenInvalidError",
            message=IDP_ID_TOKEN_INVALID_MSG.format(error=error),
            status_code=HTTP_401_UNAUTHORIZED,
        )


class IdentityProviderUserInfoInvalidError(BaseError):
    """The userinfo answer of the identity provider is unusable."""

    def __init__(self, error: str):
        super().__init__(
            name="IdentityProviderUserInfoInvalidError",
            message=IDP_USERINFO_INVALID_MSG.format(error=error),
            status_code=HTTP_401_UNAUTHORIZED,
        )


# JWT Errors


class AccessTokenInvalidError(BaseError):
    def __init__(self):
        super().__init__(
            name="AccessTokenInvalidError",
            message=ACCESS_TOKEN_MISSING_OR_INVALID,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class JwtMissingSubClaimError(BaseError):
    def __init__(self):
        super().__init__(
            name="JwtMissingSubClaimError",
            message=ID_USER_MANQUANT,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class JwtDecodeFailedError(BaseError):
    def __init__(self):
        super().__init__(
            name="JwtDecodeFailedError",
            message=INVALID_JWT_TOKEN_DECODE,
            status_code=HTTP_401_UNAUTHORIZED,
        )


# Session & Refresh Token Errors


class RefreshTokenInvalidError(BaseError):
    """Erreur levée lorsque le refresh token est invalide ou introuvable."""

    def __init__(self):
        super().__init__(
            name="RefreshTokenInvalidError",
            message=REFRESH_TOKEN_INVALID,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class RefreshTokenExpiredError(BaseError):
    """Erreur levée lorsque le refresh token est expiré."""

    def __init__(self):
        super().__init__(
            name="RefreshTokenExpiredError",
            message=REFRESH_TOKEN_EXPIRED,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class MagicLinkInvalidError(BaseError):
    """Raised when a magic link token is invalid or expired.

    Single message whatever the cause (signature, scope, expiration, unknown
    or deactivated user) so the response never tells an attacker why a token
    was refused.
    """

    def __init__(self):
        super().__init__(
            name="MagicLinkInvalidError",
            message=MAGIC_LINK_INVALIDE,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class SessionRevokedError(BaseError):
    """Erreur levée lorsque la session a été révoquée (logout ou invalidation)."""

    def __init__(self):
        super().__init__(
            name="SessionRevokedError",
            message=SESSION_REVOKED,
            status_code=HTTP_401_UNAUTHORIZED,
        )


class OrganismeExcluError(BaseError):
    """Raised at login when the organisation is on the exclusion list.

    State services and state operators have no access to IPPER. ``details``
    is rendered in the error payload: the front shows the organisation and
    the ProConnect email of the person, which it cannot read elsewhere, and
    uses ``logoutUrl`` to end the ProConnect session, since no IPPER session
    is opened.
    """

    def __init__(self, siren: str, nom: str | None, email: str, logout_url: str | None):
        self.details = {
            "siren": siren,
            "nom": nom,
            "email": email,
            "logoutUrl": logout_url,
        }
        super().__init__(
            name="OrganismeExcluError",
            message=ORGANISME_EXCLU,
            status_code=HTTP_403_FORBIDDEN,
        )
