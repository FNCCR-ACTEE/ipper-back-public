from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi.security import HTTPAuthorizationCredentials
from jwt.exceptions import PyJWTError
import pytest

from app.core.settings import CryptographySettings
from app.exceptions.auth import (
    AccessTokenInvalidError,
    JwtDecodeFailedError,
    JwtMissingSubClaimError,
)
from app.models.user import User
from app.utils.jwt import (
    MAGIC_LINK_TOKEN_SCOPE,
    create_access_token,
    create_magic_link_token,
    decode_jwt,
    decode_magic_link_token,
    get_access_token,
    to_jwt_payload,
)


class TestJwtOperations:
    """Tests for JWT operations."""

    def test_to_jwt_payload(self):
        """GIVEN a user and expiration time WHEN to_jwt_payload is called THEN returns correct payload."""
        user = User(
            id=uuid4(),
            email="test@example.com",
            prenom="John",
            nom="Doe",
            is_active=True,
        )
        expiration = datetime.now(UTC) + timedelta(hours=1)

        result = to_jwt_payload(user, expiration)

        expected = {
            "sub": str(user.id),
            "email": "test@example.com",
            "is_active": True,
            "exp": expiration,
            "prenom": "John",
            "nom": "Doe",
            "is_pending": None,
        }

        assert result == expected

    def test_create_access_token(self):
        """GIVEN a user and crypto settings WHEN create_access_token is called THEN returns encoded JWT."""
        user = User(
            id=uuid4(),
            email="test@example.com",
            prenom="John",
            nom="Doe",
            is_active=True,
        )

        crypto_settings = CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )

        with patch("app.utils.jwt.jwt.encode") as mock_encode:
            mock_encode.return_value = "encoded.jwt.token"

            result = create_access_token(user, crypto_settings)

            assert result == "encoded.jwt.token"
            mock_encode.assert_called_once()
            call_args = mock_encode.call_args
            payload = call_args[0][0]
            assert payload["sub"] == str(user.id)
            assert payload["email"] == user.email

    def test_decode_jwt_success(self):
        """GIVEN a valid token WHEN decode_jwt is called THEN returns decoded payload."""
        token = "valid.jwt.token"
        crypto_settings = CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )

        expected_payload = {"sub": "user123", "email": "test@example.com"}

        with patch("app.utils.jwt.jwt.decode") as mock_decode:
            mock_decode.return_value = expected_payload

            result = decode_jwt(token, crypto_settings)

            assert result == expected_payload
            mock_decode.assert_called_once_with(
                token, crypto_settings.secret_key, algorithms=["HS256"]
            )

    def test_decode_jwt_missing_sub(self):
        """GIVEN a token without sub claim WHEN decode_jwt is called THEN raises JwtMissingSubClaimError."""
        token = "invalid.jwt.token"
        crypto_settings = CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )

        payload_without_sub = {"email": "test@example.com"}

        with patch("app.utils.jwt.jwt.decode") as mock_decode:
            mock_decode.return_value = payload_without_sub

            with pytest.raises(JwtMissingSubClaimError):
                decode_jwt(token, crypto_settings)

    def test_decode_jwt_jwt_error(self):
        """GIVEN an invalid token WHEN decode_jwt is called THEN raises JwtDecodeFailedError."""
        token = "invalid.jwt.token"
        crypto_settings = CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )

        with patch("app.utils.jwt.jwt.decode") as mock_decode:
            mock_decode.side_effect = PyJWTError("Invalid token")

            with pytest.raises(JwtDecodeFailedError):
                decode_jwt(token, crypto_settings)

    def test_decode_jwt_rejects_scoped_token_as_access_token(self):
        """GIVEN a scoped JWT WHEN decoded without an expected scope THEN it is rejected."""
        crypto_settings = CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )
        scoped_token = create_magic_link_token(str(uuid4()), crypto_settings)

        with pytest.raises(AccessTokenInvalidError):
            decode_jwt(scoped_token, crypto_settings)


class TestMagicLinkTokens:
    """Tests for the magic link scoped tokens (review apps POC)."""

    def _crypto(self) -> CryptographySettings:
        return CryptographySettings(
            secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
            algorithm="HS256",
            token_duration=30,
        )

    def test_create_and_decode_round_trip(self):
        """GIVEN a magic link token WHEN decoded with the magic-link scope THEN payload is returned."""
        crypto_settings = self._crypto()
        user_id = str(uuid4())

        token = create_magic_link_token(user_id, crypto_settings)
        payload = decode_magic_link_token(token, crypto_settings)

        assert payload["sub"] == user_id
        assert payload["scope"] == MAGIC_LINK_TOKEN_SCOPE

    def test_access_token_is_rejected_as_magic_link_token(self):
        """GIVEN a regular access token WHEN decoded as a magic link token THEN it is rejected."""
        crypto_settings = self._crypto()
        user = User(
            id=uuid4(),
            email="test@example.com",
            prenom="John",
            nom="Doe",
            is_active=True,
        )
        access_token = create_access_token(user, crypto_settings)

        with pytest.raises(AccessTokenInvalidError):
            decode_magic_link_token(access_token, crypto_settings)


class TestTokenExtraction:
    """Tests for token extraction from request headers."""

    def test_get_access_token_success(self):
        """GIVEN valid credentials WHEN get_access_token is called THEN returns token."""
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials="valid.jwt.token"
        )

        result = get_access_token(credentials)

        assert result == "valid.jwt.token"

    def test_get_access_token_empty_credentials(self):
        """GIVEN empty credentials WHEN get_access_token is called THEN raises AccessTokenInvalidError."""
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="")

        with pytest.raises(AccessTokenInvalidError):
            get_access_token(credentials)

    def test_get_access_token_strips_whitespace(self):
        """GIVEN credentials with whitespace WHEN get_access_token is called THEN returns stripped token."""
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials="  valid.jwt.token  "
        )

        result = get_access_token(credentials)

        assert result == "valid.jwt.token"
