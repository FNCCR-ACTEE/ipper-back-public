from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from faker import Faker
from fastapi import Request
from fastapi.responses import JSONResponse
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_403_FORBIDDEN

from app.core.settings import CryptographySettings
from app.enums.login_methode import LoginMethodeEnum
from app.enums.organisme_exclu_categorie import OrganismeExcluCategorieEnum
from app.enums.role import RoleEnum
from app.exceptions.auth import (
    IdentityProviderUnavailableError,
    OrganismeExcluError,
    RefreshTokenInvalidError,
)
from app.models.organisme_exclu import OrganismeExclu
from app.models.session import SessionUser
from app.models.user import User
from app.schemas.authentication import AuthResponse, LoginRequest
from app.schemas.session import RequestMetadata
from app.schemas.user_role import UserRoleDetailResponse
from app.services.authentication import (
    get_current_user_from_token,
    handle_login,
    handle_logout,
    handle_token_refresh,
)
from app.services.identity_provider import ConnexionIdp, Identite


PROVIDER_NAME = "ProConnect"
ID_TOKEN = "provider-id-token"
REFRESH_TOKEN = "provider-refresh-token"  # pragma: allowlist secret
LOGOUT_URL = "https://idp.test/session/end?id_token_hint=provider-id-token"
REDIRECT_URI = "http://localhost:4200/authorize"


@pytest.fixture
def mock_db_session():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def faker_instance():
    return Faker("fr_FR")


@pytest.fixture
def sample_user(faker_instance):
    return User(
        id=uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        proconnect_siret=str(
            faker_instance.random_int(min=10000000000000, max=99999999999999)
        ),
        is_active=True,
        is_pending=True,
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def sample_login_payload(faker_instance):
    return LoginRequest(
        code=faker_instance.uuid4(),
        nonce=faker_instance.uuid4(),
    )


@pytest.fixture
def sample_identite(faker_instance):
    """The identity the provider returns for the login code."""
    return Identite(
        sub=faker_instance.uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        siret=str(faker_instance.random_int(min=10000000000000, max=99999999999999)),
    )


@pytest.fixture
def provider(sample_identite):
    """The identity provider port, answering the login code with ``sample_identite``."""
    provider = MagicMock()
    provider.methode = LoginMethodeEnum.oidc
    provider.provider_name = PROVIDER_NAME
    provider.authenticate = AsyncMock(
        return_value=ConnexionIdp(
            identite=sample_identite, id_token=ID_TOKEN, refresh_token=REFRESH_TOKEN
        )
    )
    provider.logout_url = AsyncMock(return_value=LOGOUT_URL)
    return provider


@pytest.fixture
def sample_crypto_settings():
    return CryptographySettings(
        secret_key="test_secret_key_32_chars_minimum_length",  # pragma: allowlist secret
        algorithm="HS256",
    )


@pytest.fixture
def sample_request_metadata(faker_instance):
    return RequestMetadata(
        ip=faker_instance.ipv4(),
        user_agent=faker_instance.user_agent(),
        browser="Test Browser",
        os="Test OS",
        device="Test Device",
    )


@pytest.fixture
def mock_request():
    """Mock FastAPI Request object."""
    request = MagicMock(spec=Request)
    request.headers = {"origin": "http://localhost:4200"}
    return request


@pytest.fixture(autouse=True)
def mock_get_organisme_exclu():
    """No SIREN is on the exclusion list unless a test says so."""
    with patch(
        "app.services.authentication.get_organisme_exclu",
        new_callable=AsyncMock,
        return_value=None,
    ) as mock_get:
        yield mock_get


@pytest.fixture
def organisme_exclu():
    return OrganismeExclu(
        siren="385290309",
        nom="ADEME - Agence de l'environnement et de la maîtrise de l'énergie",
        categorie=OrganismeExcluCategorieEnum.operateur_etat.value,
    )


class TestHandleLogin:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("is_private", "welcome_expected"),
        [
            pytest.param(False, True, id="public-agent-welcomed-at-creation"),
            pytest.param(True, False, id="private-user-waits-for-validation"),
        ],
    )
    async def test_handle_login_new_user_success(
        self,
        is_private,
        welcome_expected,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_crypto_settings,
        sample_request_metadata,
        sample_identite,
        sample_user,
    ):
        """GIVEN a new user WHEN handle_login is called THEN creates user and returns auth response.

        The welcome email goes out at creation only for a public agent: a
        private-organisation user gets it once FNCCR validates them (IS-1761).
        """
        mock_client = AsyncMock(spec=httpx.AsyncClient)

        with (
            patch(
                "app.services.authentication.get_idp_login_redirect_uri"
            ) as mock_redirect_uri,
            patch("app.services.authentication.get_user_by_email") as mock_get_user,
            patch("app.services.authentication.create_user") as mock_create_user,
            patch(
                "app.services.authentication.is_user_from_private_org",
                AsyncMock(return_value=is_private),
            ) as mock_is_private,
            patch(
                "app.services.authentication.create_access_token"
            ) as mock_create_token,
            patch(
                "app.services.authentication.build_user_session"
            ) as mock_build_session,
            patch("app.services.authentication.save_user_session") as mock_save_session,
            patch(
                "app.services.authentication.load_roles_with_organisme_details"
            ) as mock_load_roles,
            patch(
                "app.services.authentication.cleanup_expired_user_sessions"
            ) as mock_cleanup,
            patch(
                "app.services.authentication._defer_welcome_reminder"
            ) as mock_defer_reminder,
            patch(
                "app.services.authentication.send_welcome_email"
            ) as mock_send_welcome,
        ):
            # Setup mocks
            mock_redirect_uri.return_value = "http://localhost:4200/authorize"
            mock_get_user.return_value = None  # New user
            mock_create_user.return_value = sample_user
            mock_create_token.return_value = "test_jwt_token"
            mock_cleanup.return_value = 0

            mock_session_entry = SessionUser(
                id=uuid4(),
                user_id=sample_user.id,
                app_token="test_jwt_token",
                is_active=True,
                issued_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                user_agent="test",
                ip="127.0.0.1",
            )
            mock_build_session.return_value = mock_session_entry
            mock_save_session.return_value = mock_session_entry
            mock_load_roles.return_value = {}

            # Execute
            response = await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                mock_client,
                db=mock_db_session,
                session_crypto=sample_crypto_settings,
                metadata=sample_request_metadata,
            )

            # Verify
            assert isinstance(response, AuthResponse)
            # Welcome email queued at creation for a public agent only
            mock_is_private.assert_awaited_once_with(
                mock_db_session, sample_user.proconnect_siret
            )
            if welcome_expected:
                mock_send_welcome.assert_awaited_once_with(sample_user)
            else:
                mock_send_welcome.assert_not_awaited()
            # J+1 reminder is deferred for the freshly created user
            mock_defer_reminder.assert_awaited_once_with(sample_user.id)
            mock_redirect_uri.assert_called_once_with(mock_request)
            provider.authenticate.assert_awaited_once_with(
                sample_login_payload.code,
                sample_login_payload.nonce,
                REDIRECT_URI,
                mock_client,
            )
            session_kwargs = mock_build_session.call_args.kwargs
            assert session_kwargs["proconnect_id_token"] == ID_TOKEN
            assert session_kwargs["proconnect_refresh_token"] == REFRESH_TOKEN
            mock_create_user.assert_called_once_with(sample_identite, mock_db_session)
            mock_save_session.assert_called_once()
            mock_cleanup.assert_called_once()

    @pytest.mark.asyncio
    async def test_handle_login_existing_user_success(
        self,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_crypto_settings,
        sample_request_metadata,
        sample_identite,
        sample_user,
    ):
        """GIVEN an existing user WHEN handle_login is called THEN updates user and returns auth response."""
        mock_client = AsyncMock(spec=httpx.AsyncClient)

        with (
            patch(
                "app.services.authentication.get_idp_login_redirect_uri"
            ) as mock_redirect_uri,
            patch("app.services.authentication.get_user_by_email") as mock_get_user,
            patch(
                "app.services.authentication.update_user_info_if_needed"
            ) as mock_update_user,
            patch(
                "app.services.authentication.create_access_token"
            ) as mock_create_token,
            patch(
                "app.services.authentication.build_user_session"
            ) as mock_build_session,
            patch("app.services.authentication.save_user_session") as mock_save_session,
            patch(
                "app.services.authentication.load_roles_with_organisme_details"
            ) as mock_load_roles,
            patch(
                "app.services.authentication.cleanup_expired_user_sessions"
            ) as mock_cleanup,
            patch(
                "app.services.authentication._defer_welcome_reminder"
            ) as mock_defer_reminder,
            patch(
                "app.services.authentication.send_welcome_email"
            ) as mock_send_welcome,
        ):
            # Setup mocks
            mock_redirect_uri.return_value = "http://localhost:4200/authorize"
            mock_get_user.return_value = sample_user  # Existing user
            mock_update_user.return_value = sample_user
            mock_create_token.return_value = "test_jwt_token"
            mock_cleanup.return_value = 0

            mock_session_entry = SessionUser(
                id=uuid4(),
                user_id=sample_user.id,
                app_token="test_jwt_token",
                is_active=True,
                issued_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                user_agent="test",
                ip="127.0.0.1",
            )
            mock_build_session.return_value = mock_session_entry
            mock_save_session.return_value = mock_session_entry
            mock_load_roles.return_value = {
                "123456789": UserRoleDetailResponse(
                    role=RoleEnum.admin,
                    is_inherited=False,
                    op_detail=None,
                )
            }

            # Execute
            response = await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                mock_client,
                db=mock_db_session,
                session_crypto=sample_crypto_settings,
                metadata=sample_request_metadata,
            )

            # Verify
            assert isinstance(response, AuthResponse)
            # No welcome email nor J+1 reminder for an existing user.
            mock_send_welcome.assert_not_awaited()
            mock_defer_reminder.assert_not_awaited()
            mock_update_user.assert_called_once_with(
                sample_user, sample_identite, mock_db_session
            )
            mock_load_roles.assert_called_once_with(
                user=sample_user, db=mock_db_session, parents_only=False
            )

    @pytest.mark.asyncio
    async def test_handle_login_without_siret_creates_the_account(
        self,
        mock_db_session,
        mock_request,
        sample_login_payload,
        sample_crypto_settings,
        sample_request_metadata,
        sample_user,
        mock_get_organisme_exclu,
    ):
        """GIVEN a generic OIDC provider whose identity carries no SIRET
        WHEN handle_login is called
        THEN the account is created from that identity, the exclusion check
        finds nothing, and the session is opened with the provider's method
        and ID token
        """
        identite = Identite(
            sub="keycloak-sub",
            email="agent@example.org",
            prenom="A",
            nom="B",
            siret=None,
        )
        provider = MagicMock()
        provider.methode = LoginMethodeEnum.oidc
        provider.provider_name = "Keycloak"
        provider.authenticate = AsyncMock(
            return_value=ConnexionIdp(
                identite=identite, id_token="oidc-id-token", refresh_token=None
            )
        )
        client = AsyncMock(spec=httpx.AsyncClient)

        with (
            patch(
                "app.services.authentication.get_idp_login_redirect_uri",
                return_value="http://localhost:4230/authorize",
            ),
            patch("app.services.authentication.get_user_by_email", return_value=None),
            patch(
                "app.services.authentication.create_user", return_value=sample_user
            ) as mock_create_user,
            patch(
                "app.services.authentication.is_user_from_private_org",
                AsyncMock(return_value=False),
            ),
            patch("app.services.authentication.send_welcome_email"),
            patch("app.services.authentication._defer_welcome_reminder"),
            patch(
                "app.services.authentication.create_session_for_user",
                new_callable=AsyncMock,
            ) as mock_create_session,
        ):
            await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                client,
                mock_db_session,
                sample_crypto_settings,
                sample_request_metadata,
            )

        provider.authenticate.assert_awaited_once_with(
            sample_login_payload.code,
            sample_login_payload.nonce,
            "http://localhost:4230/authorize",
            client,
        )
        mock_get_organisme_exclu.assert_awaited_once_with(mock_db_session, None)
        mock_create_user.assert_called_once_with(identite, mock_db_session)
        session_kwargs = mock_create_session.await_args.kwargs
        assert session_kwargs["methode"] == LoginMethodeEnum.oidc
        assert session_kwargs["fournisseur"] == "Keycloak"
        assert session_kwargs["proconnect_id_token"] == "oidc-id-token"
        assert session_kwargs["proconnect_refresh_token"] is None


class TestLoginCounter:
    """The persistent login counter is incremented on real logins only."""

    @pytest.mark.asyncio
    async def test_successful_login_increments_the_counter(
        self,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_crypto_settings,
        sample_request_metadata,
        sample_user,
    ):
        """GIVEN an existing user completing an identity provider login
        WHEN handle_login succeeds
        THEN the persistent login counter is incremented once for that user
        """
        mock_client = AsyncMock(spec=httpx.AsyncClient)

        with (
            patch(
                "app.services.authentication.get_idp_login_redirect_uri"
            ) as mock_redirect_uri,
            patch("app.services.authentication.get_user_by_email") as mock_get_user,
            patch(
                "app.services.authentication.update_user_info_if_needed"
            ) as mock_update_user,
            patch(
                "app.services.authentication.create_access_token"
            ) as mock_create_token,
            patch(
                "app.services.authentication.build_user_session"
            ) as mock_build_session,
            patch("app.services.authentication.save_user_session") as mock_save_session,
            patch(
                "app.services.authentication.increment_user_login_count"
            ) as mock_increment,
            patch(
                "app.services.authentication.load_roles_with_organisme_details"
            ) as mock_load_roles,
            patch(
                "app.services.authentication.cleanup_expired_user_sessions"
            ) as mock_cleanup,
        ):
            mock_redirect_uri.return_value = "http://localhost:4200/authorize"
            mock_get_user.return_value = sample_user
            mock_update_user.return_value = sample_user
            mock_create_token.return_value = "test_jwt_token"
            mock_cleanup.return_value = 0

            session_entry = SessionUser(
                id=uuid4(),
                user_id=sample_user.id,
                app_token="test_jwt_token",
                is_active=True,
                issued_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            mock_build_session.return_value = session_entry
            mock_save_session.return_value = session_entry
            mock_load_roles.return_value = {}

            await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                mock_client,
                db=mock_db_session,
                session_crypto=sample_crypto_settings,
                metadata=sample_request_metadata,
            )

            mock_increment.assert_awaited_once_with(sample_user.id, mock_db_session)

    @pytest.mark.asyncio
    async def test_failed_login_does_not_increment_the_counter(
        self,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_crypto_settings,
        sample_request_metadata,
    ):
        """GIVEN an identity provider exchange that fails
        WHEN handle_login is called
        THEN the counter is left untouched
        """
        mock_client = AsyncMock(spec=httpx.AsyncClient)

        with (
            patch(
                "app.services.authentication.get_idp_login_redirect_uri"
            ) as mock_redirect_uri,
            patch(
                "app.services.authentication.increment_user_login_count"
            ) as mock_increment,
        ):
            mock_redirect_uri.return_value = "http://localhost:4200/authorize"
            provider.authenticate.side_effect = httpx.HTTPError("provider unavailable")

            with pytest.raises(httpx.HTTPError):
                await handle_login(
                    mock_request,
                    sample_login_payload,
                    provider,
                    mock_client,
                    db=mock_db_session,
                    session_crypto=sample_crypto_settings,
                    metadata=sample_request_metadata,
                )

            mock_increment.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_token_refresh_does_not_increment_the_counter(
        self, mock_db_session, sample_crypto_settings, sample_user
    ):
        """GIVEN a valid refresh token
        WHEN the tokens are rotated
        THEN the counter is untouched and no LOGIN event is written: a
        rotation is not a new login
        """
        session = SessionUser(
            id=uuid4(),
            user_id=sample_user.id,
            app_token="old_token",
            refresh_token_hash="hashed",
            is_active=True,
            issued_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            refresh_expires_at=datetime.now(UTC) + timedelta(hours=12),
        )

        with (
            patch("app.services.authentication.hash_refresh_token") as mock_hash,
            patch(
                "app.services.authentication.get_session_by_refresh_hash"
            ) as mock_get_session,
            patch("app.services.authentication.verify_refresh_token") as mock_verify,
            patch("app.services.authentication.get_user_by_id") as mock_get_user,
            patch("app.services.authentication.create_access_token") as mock_create,
            patch("app.services.authentication.update_session_tokens") as mock_update,
            patch(
                "app.services.authentication.load_roles_with_organisme_details"
            ) as mock_load_roles,
            patch(
                "app.services.authentication.increment_user_login_count"
            ) as mock_increment,
            patch("app.services.authentication.log_login_audit") as mock_login_audit,
        ):
            mock_hash.return_value = "hashed"
            mock_get_session.return_value = session
            mock_verify.return_value = True
            mock_get_user.return_value = sample_user
            mock_create.return_value = "new_token"
            mock_update.return_value = session
            mock_load_roles.return_value = {}

            await handle_token_refresh(
                "some_refresh_token",
                db=mock_db_session,
                crypto=sample_crypto_settings,
            )

            mock_increment.assert_not_awaited()
            mock_login_audit.assert_not_awaited()


class TestHandleLogout:
    @pytest.mark.asyncio
    async def test_handle_logout_provider_without_logout_endpoint(
        self, mock_db_session, sample_crypto_settings, sample_user, mock_request
    ):
        """GIVEN a session with an ID token and a provider without end-session endpoint
        WHEN handle_logout is called
        THEN the session is closed and the logout URL is null
        """
        provider = MagicMock()
        provider.logout_url = AsyncMock(return_value=None)
        session = SessionUser(
            id=uuid4(),
            user_id=sample_user.id,
            app_token="test_app_token",
            proconnect_id_token="oidc-id-token",
            is_active=True,
            issued_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

        with (
            patch(
                "app.services.authentication.decode_jwt",
                return_value={"sub": str(sample_user.id)},
            ),
            patch(
                "app.services.authentication.get_active_user_session",
                return_value=session,
            ),
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri",
                return_value="http://localhost:4230/logout",
            ),
        ):
            response = await handle_logout(
                "token",
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

        assert json.loads(response.body) == {"logout_url": None}
        mock_invalidate.assert_called_once_with(sample_user.id, mock_db_session)
        assert provider.logout_url.await_args.args[:2] == (
            "oidc-id-token",
            "http://localhost:4230/logout",
        )

    @pytest.mark.asyncio
    async def test_handle_logout_with_provider_unreachable(
        self, mock_db_session, sample_crypto_settings, sample_user, mock_request
    ):
        """GIVEN a session with an ID token and a provider that cannot be reached
        WHEN handle_logout is called
        THEN the session is closed and the logout URL is null instead of an error
        """
        provider = MagicMock()
        provider.logout_url = AsyncMock(side_effect=IdentityProviderUnavailableError())
        session = SessionUser(
            id=uuid4(),
            user_id=sample_user.id,
            app_token="test_app_token",
            proconnect_id_token="oidc-id-token",
            is_active=True,
            issued_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

        with (
            patch(
                "app.services.authentication.decode_jwt",
                return_value={"sub": str(sample_user.id)},
            ),
            patch(
                "app.services.authentication.get_active_user_session",
                return_value=session,
            ),
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri",
                return_value="http://localhost:4230/logout",
            ),
        ):
            response = await handle_logout(
                "token",
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

        assert json.loads(response.body) == {"logout_url": None}
        mock_invalidate.assert_called_once_with(sample_user.id, mock_db_session)

    @pytest.mark.asyncio
    async def test_handle_logout_success_with_provider_token(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
        provider,
        mock_request,
    ):
        """GIVEN an active session with a provider ID token
        WHEN handle_logout is called
        THEN the session is closed and the provider logout URL is returned
        """
        test_token = "valid_jwt_token"
        proconnect_id_token = "proconnect_id_token_value"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch(
                "app.services.authentication.get_active_user_session"
            ) as mock_get_session,
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri"
            ) as mock_logout_uri,
        ):
            # Setup mocks
            mock_decode.return_value = {"sub": str(sample_user.id)}

            mock_session = SessionUser(
                id=uuid4(),
                user_id=sample_user.id,
                app_token="test_app_token",
                proconnect_id_token=proconnect_id_token,
                is_active=True,
                issued_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                ip="127.0.0.1",
                user_agent="test",
            )
            mock_get_session.return_value = mock_session
            mock_invalidate.return_value = None
            mock_logout_uri.return_value = "http://localhost:4200/login"

            # Execute
            response = await handle_logout(
                test_token,
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

            # Verify
            assert isinstance(response, JSONResponse)
            mock_decode.assert_called_once_with(test_token, sample_crypto_settings)
            mock_get_session.assert_called_once_with(sample_user.id, mock_db_session)
            mock_invalidate.assert_called_once_with(sample_user.id, mock_db_session)
            mock_logout_uri.assert_called_once_with(mock_request)

            response_data = json.loads(response.body)
            assert response_data["logout_url"] == LOGOUT_URL
            assert provider.logout_url.await_args.args[:2] == (
                proconnect_id_token,
                "http://localhost:4200/login",
            )

    @pytest.mark.asyncio
    async def test_handle_logout_success_without_provider_token(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
        provider,
        mock_request,
    ):
        """GIVEN session without provider ID token WHEN handle_logout is called THEN returns a null logout URL (front redirects to its own login page)."""
        test_token = "valid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch(
                "app.services.authentication.get_active_user_session"
            ) as mock_get_session,
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri"
            ) as mock_logout_uri,
        ):
            mock_decode.return_value = {"sub": str(sample_user.id)}

            mock_session = SessionUser(
                id=uuid4(),
                user_id=sample_user.id,
                app_token="test_app_token",
                proconnect_id_token=None,
                is_active=True,
                issued_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                ip="127.0.0.1",
                user_agent="test",
            )
            mock_get_session.return_value = mock_session
            mock_invalidate.return_value = None
            mock_logout_uri.return_value = "http://localhost:4200/login"

            response = await handle_logout(
                test_token,
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

            assert isinstance(response, JSONResponse)

            response_data = json.loads(response.body)
            assert response_data["logout_url"] is None
            mock_invalidate.assert_called_once_with(sample_user.id, mock_db_session)

    @pytest.mark.asyncio
    async def test_handle_logout_no_active_session(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
        provider,
        mock_request,
    ):
        """GIVEN no active session WHEN handle_logout is called THEN returns a null logout URL (nothing to terminate on the provider side)."""
        test_token = "valid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch(
                "app.services.authentication.get_active_user_session"
            ) as mock_get_session,
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri"
            ) as mock_logout_uri,
        ):
            mock_decode.return_value = {"sub": str(sample_user.id)}
            mock_get_session.return_value = None
            mock_invalidate.return_value = None
            mock_logout_uri.return_value = "http://localhost:4200/login"

            response = await handle_logout(
                test_token,
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

            assert isinstance(response, JSONResponse)
            mock_invalidate.assert_called_once_with(sample_user.id, mock_db_session)

            response_data = json.loads(response.body)
            assert response_data["logout_url"] is None

    @pytest.mark.asyncio
    async def test_handle_logout_invalid_token(
        self,
        mock_db_session,
        sample_crypto_settings,
        provider,
        mock_request,
    ):
        """GIVEN token without sub claim WHEN handle_logout is called THEN returns logout URL without invalidation."""
        test_token = "invalid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch(
                "app.services.authentication.get_active_user_session"
            ) as mock_get_session,
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri"
            ) as mock_logout_uri,
        ):
            mock_decode.return_value = {"exp": 1234567890}
            mock_logout_uri.return_value = "http://localhost:4200/login"

            response = await handle_logout(
                test_token,
                sample_crypto_settings,
                mock_db_session,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_request,
            )

            assert isinstance(response, JSONResponse)
            mock_decode.assert_called_once_with(test_token, sample_crypto_settings)
            mock_get_session.assert_not_called()
            mock_invalidate.assert_not_called()

            response_data = json.loads(response.body)
            assert "logout_url" in response_data


class TestGetCurrentUserFromToken:
    @pytest.mark.asyncio
    async def test_get_current_user_from_token_success(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
    ):
        """GIVEN valid token WHEN get_current_user_from_token is called THEN returns user with roles."""
        test_token = "valid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch("app.services.user.get_user_by_id") as mock_get_user,
            patch(
                "app.services.user.load_roles_with_organisme_details"
            ) as mock_load_roles,
        ):
            mock_decode.return_value = {"sub": str(sample_user.id)}
            mock_get_user.return_value = sample_user
            mock_load_roles.return_value = {
                "123456789": UserRoleDetailResponse(
                    role=RoleEnum.admin,
                    is_inherited=False,
                    op_detail=None,
                )
            }

            result = await get_current_user_from_token(
                test_token,
                sample_crypto_settings,
                mock_db_session,
            )

            mock_decode.assert_called_once_with(test_token, sample_crypto_settings)
            mock_get_user.assert_called_once_with(
                user_id=str(sample_user.id),
                db=mock_db_session,
                error_status=HTTP_403_FORBIDDEN,
            )
            mock_load_roles.assert_called_once_with(
                user=sample_user, db=mock_db_session, parents_only=False
            )

            assert result.id == sample_user.id
            assert result.email == sample_user.email
            assert len(result.roles) == 1
            assert result.roles["123456789"].role == RoleEnum.admin

    @pytest.mark.asyncio
    async def test_get_current_user_from_token_no_roles(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
    ):
        """GIVEN valid token for user with no roles WHEN called THEN returns user with empty roles."""
        test_token = "valid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch("app.services.user.get_user_by_id") as mock_get_user,
            patch(
                "app.services.user.load_roles_with_organisme_details"
            ) as mock_load_roles,
        ):
            mock_decode.return_value = {"sub": str(sample_user.id)}
            mock_get_user.return_value = sample_user
            mock_load_roles.return_value = {}

            result = await get_current_user_from_token(
                test_token,
                sample_crypto_settings,
                mock_db_session,
            )

            assert result.id == sample_user.id
            assert result.email == sample_user.email
            assert result.roles == {}

    @pytest.mark.asyncio
    async def test_get_current_user_from_token_invalid_payload(
        self,
        mock_db_session,
        sample_crypto_settings,
    ):
        """GIVEN token without sub key WHEN called THEN raises KeyError."""
        test_token = "invalid_jwt_token"

        with (
            patch("app.services.authentication.decode_jwt") as mock_decode,
            patch("app.services.authentication.get_user_by_id") as mock_get_user,
        ):
            mock_decode.return_value = {"exp": 1234567890}

            with pytest.raises(KeyError):
                await get_current_user_from_token(
                    test_token,
                    sample_crypto_settings,
                    mock_db_session,
                )

            mock_decode.assert_called_once_with(test_token, sample_crypto_settings)
            mock_get_user.assert_not_called()


class TestOrganismeExclu:
    """IS-2154: state services and operators are stopped at login."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "has_account",
        [
            pytest.param(False, id="unknown-user"),
            pytest.param(True, id="existing-user"),
        ],
    )
    async def test_login_of_an_excluded_siren_is_refused(
        self,
        has_account,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_identite,
        sample_crypto_settings,
        sample_request_metadata,
        sample_user,
        organisme_exclu,
        mock_get_organisme_exclu,
    ):
        """GIVEN an identity provider SIRET whose SIREN is on the exclusion list
        WHEN handle_login is called
        THEN a 403 carries the SIREN, the name, the email and the provider logout URL,
        and no user nor session is created (existing sessions are closed)
        """
        mock_get_organisme_exclu.return_value = organisme_exclu
        identite = replace(sample_identite, siret="38529030900454")
        provider.authenticate.return_value = ConnexionIdp(
            identite=identite, id_token=ID_TOKEN, refresh_token=REFRESH_TOKEN
        )

        with (
            patch("app.services.authentication.get_idp_login_redirect_uri"),
            patch(
                "app.services.authentication.get_user_by_email",
                return_value=sample_user if has_account else None,
            ),
            patch(
                "app.services.authentication.resolve_nom_organisme_exclu",
                new_callable=AsyncMock,
                return_value="AGENCE DE L'ENVIRONNEMENT",
            ),
            patch(
                "app.services.authentication.get_idp_logout_redirect_uri",
                return_value="http://localhost:4200/logout",
            ),
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch("app.services.authentication.create_user") as mock_create_user,
            patch(
                "app.services.authentication.update_user_info_if_needed"
            ) as mock_update_user,
            patch("app.services.authentication.send_welcome_email") as mock_welcome,
            patch(
                "app.services.authentication._defer_welcome_reminder"
            ) as mock_reminder,
            patch("app.services.authentication.save_user_session") as mock_save,
            patch(
                "app.services.authentication.increment_user_login_count"
            ) as mock_increment,
            pytest.raises(OrganismeExcluError) as exc_info,
        ):
            await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_db_session,
                sample_crypto_settings,
                sample_request_metadata,
            )

        error = exc_info.value
        assert error.status_code == HTTP_403_FORBIDDEN
        assert error.details["siren"] == "385290309"
        assert error.details["nom"] == "AGENCE DE L'ENVIRONNEMENT"
        assert error.details["email"] == identite.email
        assert error.details["logoutUrl"] == LOGOUT_URL
        assert provider.logout_url.await_args.args[:2] == (
            ID_TOKEN,
            "http://localhost:4200/logout",
        )
        mock_get_organisme_exclu.assert_awaited_once_with(
            mock_db_session, "38529030900454"
        )
        for untouched in (
            mock_create_user,
            mock_update_user,
            mock_welcome,
            mock_reminder,
            mock_save,
            mock_increment,
        ):
            untouched.assert_not_called()
        if has_account:
            mock_invalidate.assert_awaited_once_with(sample_user.id, mock_db_session)
        else:
            mock_invalidate.assert_not_called()

    @pytest.mark.asyncio
    async def test_without_provider_siret_the_stored_siret_is_checked(
        self,
        mock_db_session,
        mock_request,
        sample_login_payload,
        provider,
        sample_identite,
        sample_crypto_settings,
        sample_request_metadata,
        sample_user,
        organisme_exclu,
        mock_get_organisme_exclu,
    ):
        """GIVEN a provider sending no SIRET for an account whose stored SIRET is
        on the exclusion list, and a provider unreachable for the logout URL
        WHEN handle_login is called
        THEN the stored SIRET is checked, the login refused, and the refusal
        still reaches the user with a null logout URL
        """
        mock_get_organisme_exclu.return_value = organisme_exclu
        sample_user.proconnect_siret = "38529030900454"
        provider.authenticate.return_value = ConnexionIdp(
            identite=replace(sample_identite, siret=None),
            id_token=ID_TOKEN,
            refresh_token=REFRESH_TOKEN,
        )
        provider.logout_url.side_effect = IdentityProviderUnavailableError()

        with (
            patch("app.services.authentication.get_idp_login_redirect_uri"),
            patch(
                "app.services.authentication.get_user_by_email",
                return_value=sample_user,
            ),
            patch(
                "app.services.authentication.resolve_nom_organisme_exclu",
                new_callable=AsyncMock,
                return_value="ADEME",
            ),
            patch("app.services.authentication.get_idp_logout_redirect_uri"),
            patch("app.services.authentication.invalidate_user_session"),
            pytest.raises(OrganismeExcluError) as exc_info,
        ):
            await handle_login(
                mock_request,
                sample_login_payload,
                provider,
                AsyncMock(spec=httpx.AsyncClient),
                mock_db_session,
                sample_crypto_settings,
                sample_request_metadata,
            )

        assert exc_info.value.details["logoutUrl"] is None
        mock_get_organisme_exclu.assert_awaited_once_with(
            mock_db_session, "38529030900454"
        )

    @pytest.mark.asyncio
    async def test_token_refresh_of_an_excluded_siren_ends_the_session(
        self,
        mock_db_session,
        sample_crypto_settings,
        sample_user,
        organisme_exclu,
        mock_get_organisme_exclu,
    ):
        """GIVEN an open session of a user whose SIREN is on the exclusion list
        WHEN the tokens are refreshed
        THEN the refresh is refused and the sessions of the user are closed
        """
        mock_get_organisme_exclu.return_value = organisme_exclu
        session = SessionUser(
            id=uuid4(),
            user_id=sample_user.id,
            app_token="old_token",
            refresh_token_hash="hashed",
            is_active=True,
            issued_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            refresh_expires_at=datetime.now(UTC) + timedelta(hours=12),
        )

        with (
            patch("app.services.authentication.hash_refresh_token"),
            patch(
                "app.services.authentication.get_session_by_refresh_hash",
                return_value=session,
            ),
            patch(
                "app.services.authentication.verify_refresh_token", return_value=True
            ),
            patch(
                "app.services.authentication.get_user_by_id", return_value=sample_user
            ),
            patch(
                "app.services.authentication.invalidate_user_session"
            ) as mock_invalidate,
            patch("app.services.authentication.update_session_tokens") as mock_update,
            pytest.raises(RefreshTokenInvalidError),
        ):
            await handle_token_refresh(
                "some_refresh_token",
                db=mock_db_session,
                crypto=sample_crypto_settings,
            )

        mock_invalidate.assert_awaited_once_with(sample_user.id, mock_db_session)
        mock_update.assert_not_called()
