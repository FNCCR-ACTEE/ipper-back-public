"""Unit tests for the magic link login service (review apps POC)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
import jwt
import pytest

from app.core.settings import CryptographySettings, Settings
from app.enums.login_methode import LoginMethodeEnum
from app.exceptions.auth import MagicLinkInvalidError
from app.exceptions.user import UserNotFoundError
from app.models.user import User
from app.services.magic_link import (
    handle_magic_link_consume,
    handle_magic_link_request,
)
from app.utils.jwt import MAGIC_LINK_TOKEN_SCOPE, create_magic_link_token


DEFER = "app.services.magic_link.send_magic_link.defer_async"

BLOCKED_ENVIRONMENTS = [
    "ademe-integration",
    "ademe-recette",
    "ademe-preproduction",
    "ademe-production",
]


@pytest.fixture
def crypto_settings() -> CryptographySettings:
    return CryptographySettings(
        secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
        algorithm="HS256",
        token_duration=30,
    )


@pytest.fixture
def enabled_settings() -> Settings:
    return Settings(environment="local", magic_link_enabled=True)


@pytest.fixture
def sample_user() -> User:
    return User(
        id=uuid4(),
        email="magic@fnccr.asso.fr",
        prenom="Magic",
        nom="User",
        is_active=True,
        is_pending=False,
    )


class TestMagicLinkGuard:
    """Environment guard shared by the request and consume flows."""

    async def test_request_refused_when_flag_disabled(self, crypto_settings):
        """
        GIVEN the magic link flag disabled
        WHEN requesting a magic link
        THEN the guard refuses with a 403
        """
        settings = Settings(environment="local", magic_link_enabled=False)

        with pytest.raises(HTTPException) as exc_info:
            await handle_magic_link_request(
                email="someone@fnccr.asso.fr",
                db=AsyncMock(),
                settings=settings,
            )

        assert exc_info.value.status_code == 403

    async def test_request_refused_on_ademe_environments_even_with_flag(
        self, crypto_settings
    ):
        """
        GIVEN an ADEME environment with the flag force-enabled
        WHEN requesting a magic link
        THEN the hard blocklist still refuses with a 403
        """
        for environment in BLOCKED_ENVIRONMENTS:
            settings = Settings(environment=environment, magic_link_enabled=True)

            with pytest.raises(HTTPException) as exc_info:
                await handle_magic_link_request(
                    email="someone@fnccr.asso.fr",
                    db=AsyncMock(),
                    settings=settings,
                )

            assert exc_info.value.status_code == 403

    async def test_consume_refused_when_flag_disabled(self, crypto_settings):
        """
        GIVEN the magic link flag disabled
        WHEN consuming a token
        THEN the guard refuses with a 403 before any token validation
        """
        settings = Settings(environment="local", magic_link_enabled=False)

        with pytest.raises(HTTPException) as exc_info:
            await handle_magic_link_consume(
                token="whatever",
                db=AsyncMock(),
                settings=settings,
                session_crypto=crypto_settings,
                metadata=None,
            )

        assert exc_info.value.status_code == 403


class TestMagicLinkRequest:
    """Magic link request flow: user lookup then task defer (no token built here)."""

    async def test_unknown_email_is_silently_ignored(self, enabled_settings):
        """
        GIVEN an email matching no account
        WHEN requesting a magic link
        THEN nothing is deferred and no error is raised (anti-enumeration)
        """
        defer = AsyncMock()

        with (
            patch(
                "app.services.magic_link.get_user_by_email",
                AsyncMock(return_value=None),
            ),
            patch(DEFER, defer),
        ):
            await handle_magic_link_request(
                email="unknown@fnccr.asso.fr",
                db=AsyncMock(),
                settings=enabled_settings,
            )

        defer.assert_not_awaited()

    async def test_known_email_defers_task_with_user_id_only(
        self, enabled_settings, sample_user
    ):
        """
        GIVEN an email matching an existing account
        WHEN requesting a magic link
        THEN only the user id is deferred, so no credential reaches the job queue
        """
        defer = AsyncMock()

        with (
            patch(
                "app.services.magic_link.get_user_by_email",
                AsyncMock(return_value=sample_user),
            ),
            patch(DEFER, defer),
        ):
            await handle_magic_link_request(
                email=sample_user.email,
                db=AsyncMock(),
                settings=enabled_settings,
            )

        defer.assert_awaited_once_with(user_id=str(sample_user.id))

    async def test_defer_failure_never_fails_the_request(
        self, enabled_settings, sample_user
    ):
        """
        GIVEN a worker connector refusing the defer
        WHEN requesting a magic link
        THEN the failure is swallowed so the route still answers a uniform 202
        """
        with (
            patch(
                "app.services.magic_link.get_user_by_email",
                AsyncMock(return_value=sample_user),
            ),
            patch(DEFER, AsyncMock(side_effect=RuntimeError("connector down"))),
        ):
            await handle_magic_link_request(
                email=sample_user.email,
                db=AsyncMock(),
                settings=enabled_settings,
            )


class TestMagicLinkConsume:
    """Magic link consume flow: token validation and session creation."""

    async def test_valid_token_creates_session(
        self, enabled_settings, crypto_settings, sample_user
    ):
        """
        GIVEN a valid magic link token for an existing user
        WHEN consuming it
        THEN a regular application session is created for that user
        """
        token = create_magic_link_token(str(sample_user.id), crypto_settings)
        session_mock = AsyncMock(return_value="auth-response")
        metadata = object()
        db = AsyncMock()

        with (
            patch(
                "app.services.magic_link.get_user_by_id",
                AsyncMock(return_value=sample_user),
            ),
            patch("app.services.magic_link.create_session_for_user", session_mock),
        ):
            result = await handle_magic_link_consume(
                token=token,
                db=db,
                settings=enabled_settings,
                session_crypto=crypto_settings,
                metadata=metadata,
            )

        assert result == "auth-response"
        session_mock.assert_awaited_once_with(
            sample_user,
            db,
            crypto_settings,
            metadata,
            methode=LoginMethodeEnum.magic_link,
        )

    async def test_expired_token_is_refused(
        self, enabled_settings, crypto_settings, sample_user
    ):
        """
        GIVEN an expired magic link token
        WHEN consuming it
        THEN the generic 401 magic link error is raised
        """
        expired_payload = {
            "sub": str(sample_user.id),
            "scope": MAGIC_LINK_TOKEN_SCOPE,
            "exp": datetime.now(UTC) - timedelta(minutes=1),
        }
        expired_token = jwt.encode(
            expired_payload,
            crypto_settings.secret_key,
            algorithm=crypto_settings.algorithm,
        )

        with pytest.raises(MagicLinkInvalidError):
            await handle_magic_link_consume(
                token=expired_token,
                db=AsyncMock(),
                settings=enabled_settings,
                session_crypto=crypto_settings,
                metadata=None,
            )

    async def test_access_token_is_refused_as_magic_link(
        self, enabled_settings, crypto_settings, sample_user
    ):
        """
        GIVEN a regular access token (no magic-link scope)
        WHEN consuming it as a magic link
        THEN the scope check refuses it with the generic 401 error
        """
        access_payload = {
            "sub": str(sample_user.id),
            "email": sample_user.email,
            "exp": datetime.now(UTC) + timedelta(minutes=30),
        }
        access_token = jwt.encode(
            access_payload,
            crypto_settings.secret_key,
            algorithm=crypto_settings.algorithm,
        )

        with pytest.raises(MagicLinkInvalidError):
            await handle_magic_link_consume(
                token=access_token,
                db=AsyncMock(),
                settings=enabled_settings,
                session_crypto=crypto_settings,
                metadata=None,
            )

    async def test_inactive_user_is_refused_with_same_error(
        self, enabled_settings, crypto_settings, sample_user
    ):
        """
        GIVEN a valid token whose user has been deactivated
        WHEN consuming it
        THEN the same generic 401 error is raised and no session is created
        """
        sample_user.is_active = False
        token = create_magic_link_token(str(sample_user.id), crypto_settings)
        create_session = AsyncMock()

        with (
            patch(
                "app.services.magic_link.get_user_by_id",
                AsyncMock(return_value=sample_user),
            ),
            patch("app.services.magic_link.create_session_for_user", create_session),
            pytest.raises(MagicLinkInvalidError),
        ):
            await handle_magic_link_consume(
                token=token,
                db=AsyncMock(),
                settings=enabled_settings,
                session_crypto=crypto_settings,
                metadata=None,
            )

        create_session.assert_not_awaited()

    async def test_unknown_user_is_refused_with_same_error(
        self, enabled_settings, crypto_settings
    ):
        """
        GIVEN a valid token whose user no longer exists
        WHEN consuming it
        THEN the same generic 401 error is raised (no oracle)
        """
        token = create_magic_link_token(str(uuid4()), crypto_settings)

        with (
            patch(
                "app.services.magic_link.get_user_by_id",
                AsyncMock(side_effect=UserNotFoundError("Membre non trouvé")),
            ),
            pytest.raises(MagicLinkInvalidError),
        ):
            await handle_magic_link_consume(
                token=token,
                db=AsyncMock(),
                settings=enabled_settings,
                session_crypto=crypto_settings,
                metadata=None,
            )
