"""Generic JWT utilities for token creation, validation, and refresh token management."""

from datetime import UTC, datetime, timedelta
import hashlib
import logging
import secrets

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from jwt.exceptions import PyJWTError

from app.core.settings import CryptographySettings
from app.exceptions.auth import (
    AccessTokenInvalidError,
    JwtDecodeFailedError,
    JwtMissingSubClaimError,
)
from app.models.user import User


# Explicit scheme_name: it is the key of the OpenAPI security scheme, i.e. the
# entry shown in the Swagger Authorize dialog and the identifier targeted by
# preauthorizeApiKey — pin it rather than rely on FastAPI deriving it from the
# class name.
bearer_scheme = HTTPBearer(scheme_name="HTTPBearer")
logger = logging.getLogger(__name__)


def to_jwt_payload(user: User, expiration_time: datetime) -> dict:
    return {
        "sub": str(user.id),
        "email": user.email,
        "is_pending": user.is_pending,
        "is_active": user.is_active,
        "exp": expiration_time,
        "prenom": user.prenom,
        "nom": user.nom,
    }


def create_access_token(user: User, session_crypto: CryptographySettings) -> str:
    expiration_time = datetime.now(UTC) + timedelta(
        minutes=session_crypto.token_duration
    )

    token_data = to_jwt_payload(user, expiration_time)
    to_encode = token_data.copy()
    return jwt.encode(
        to_encode, session_crypto.secret_key, algorithm=session_crypto.algorithm
    )


def decode_jwt(
    token: str,
    crypto: CryptographySettings,
    expected_scope: str | None = None,
) -> dict:
    """Decode a JWT, enforcing a strict scope partition between token kinds.

    The ``scope`` claim must match ``expected_scope`` exactly: an access token
    (no scope) is refused wherever a scoped token is expected, and a scoped
    token (e.g. magic link) is refused everywhere else — it must never grant
    regular Bearer access to the API.
    """
    try:
        payload = jwt.decode(token, crypto.secret_key, algorithms=[crypto.algorithm])
        if not payload.get("sub"):
            raise JwtMissingSubClaimError()
        if payload.get("scope") != expected_scope:
            raise AccessTokenInvalidError()
        return payload
    except PyJWTError:
        raise JwtDecodeFailedError()


def get_access_token(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    token = credentials.credentials
    if not token:
        logger.warning("Missing token in request Authorization header")
        raise AccessTokenInvalidError()
    logger.debug("Token received")
    return token.strip()


# Magic Link Tokens (review apps POC)

MAGIC_LINK_TOKEN_SCOPE = "magic-link"
MAGIC_LINK_TOKEN_TTL_MINUTES = 15


def create_magic_link_token(user_id: str, crypto: CryptographySettings) -> str:
    """Create the short-lived scoped JWT carried by a magic login link."""
    expiration_time = datetime.now(UTC) + timedelta(
        minutes=MAGIC_LINK_TOKEN_TTL_MINUTES
    )
    payload = {
        "sub": user_id,
        "scope": MAGIC_LINK_TOKEN_SCOPE,
        "exp": expiration_time,
    }
    return jwt.encode(payload, crypto.secret_key, algorithm=crypto.algorithm)


def decode_magic_link_token(token: str, crypto: CryptographySettings) -> dict:
    """Decode a magic link token, rejecting any JWT without the magic-link scope."""
    return decode_jwt(token, crypto, expected_scope=MAGIC_LINK_TOKEN_SCOPE)


# Refresh Token Utilities


def create_refresh_token() -> str:
    """Generate a secure refresh token (256 bits, URL-safe base64)."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    """Hash refresh token for secure storage using SHA-256."""
    return hashlib.sha256(token.encode()).hexdigest()


def derive_secret(purpose: str, secret_key: str) -> bytes:
    """A 32-byte key for one purpose, derived from the application secret.

    Every worker and replica derives the same key, unlike a key generated at
    startup, and two purposes never share one. ``purpose`` names the usage
    (``"mcp-request-state"``, ``"mcp-oauth-jwt"``...).
    """
    return hashlib.sha256(f"ipper-{purpose}:{secret_key}".encode()).digest()


def verify_refresh_token(token: str, stored_hash: str) -> bool:
    """
    Verify refresh token against stored hash.

    Uses timing-safe comparison to prevent timing attacks.
    """
    return secrets.compare_digest(hash_refresh_token(token), stored_hash)
