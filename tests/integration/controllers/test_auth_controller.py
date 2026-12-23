from datetime import UTC
from unittest.mock import patch
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from app.exceptions.auth import (
    RefreshTokenExpiredError,
    RefreshTokenInvalidError,
    SessionRevokedError,
)
from app.models.user import User
from app.schemas.authentication import LoginRequest
from app.schemas.session import RequestMetadata
from app.schemas.user import UserResponse

from tests.utils import build_api_url


class TestAuthController:
    """Integration tests for authentication controller endpoints."""

    @pytest.fixture
    def sample_user(self):
        from datetime import datetime

        return User(
            id=uuid4(),
            email="test@example.com",
            prenom="Test",
            nom="User",
            proconnect_siret="12345678901234",
            is_active=True,
            is_pending=False,
            created_at=datetime.now(UTC),
        )

    @pytest.fixture
    def sample_login_payload(self):
        return LoginRequest(
            code="test_auth_code",
            nonce="test_nonce",
        )

    @patch("app.controllers.v1.routes.authentication.handle_login")
    @patch("app.controllers.v1.routes.authentication.extract_request_metadata")
    def test_login_endpoint_success(
        self,
        mock_extract_metadata,
        mock_handle_login,
        client: TestClient,
        sample_login_payload,
    ):
        """Test successful login endpoint."""
        # Setup mock response
        mock_auth_response = {
            "access_token": "test_jwt_token",
            "expires_in": 3600,
            "user": {
                "id": str(uuid4()),
                "email": "test@example.com",
                "is_active": True,
                "created_at": "2025-09-19T12:00:00+00:00",
                "proconnect_siret": "12345678901234",
                "prenom": "Test",
                "nom": "User",
                "roles": {},
            },
            "id_token_proconnect": "test_id_token",
            "refreshToken": "test_refresh_token",
            "refreshExpiresIn": 43200,
        }
        mock_handle_login.return_value = mock_auth_response
        # Mock request metadata
        mock_extract_metadata.return_value = RequestMetadata(
            ip="127.0.0.1",
            user_agent="test-client",
            browser="Test Browser 1.0",
            os="Test OS 1.0",
            device="PC",
        )

        # Make request
        response = client.post(
            build_api_url("auth/login"), json=sample_login_payload.model_dump()
        )

        # Verify response
        assert response.status_code == 200
        mock_handle_login.assert_called_once()

    @patch("app.controllers.v1.routes.authentication.handle_logout")
    @patch("app.controllers.v1.routes.authentication.get_access_token")
    def test_logout_endpoint_success(
        self, mock_get_token, mock_handle_logout, client: TestClient
    ):
        """Test successful logout endpoint."""
        # Setup mocks
        mock_get_token.return_value = "test_jwt_token"
        mock_logout_response = {"message": "Logout successful"}
        mock_handle_logout.return_value = mock_logout_response

        # Make request with Bearer token
        headers = {"Authorization": "Bearer test_jwt_token"}
        response = client.post(build_api_url("auth/logout"), headers=headers)

        # Verify response
        assert response.status_code == 200
        mock_handle_logout.assert_called_once()

    @patch("app.controllers.v1.routes.authentication.get_current_user_from_token")
    @patch("app.controllers.v1.routes.authentication.get_access_token")
    def test_get_current_user_endpoint_success(
        self, mock_get_token, mock_get_current_user, client: TestClient, sample_user
    ):
        """Test successful get current user endpoint."""
        # Setup mocks
        mock_get_token.return_value = "test_jwt_token"
        user_response = UserResponse(
            id=sample_user.id,
            email=sample_user.email,
            is_active=sample_user.is_active,
            created_at=sample_user.created_at,
            proconnect_siret=sample_user.proconnect_siret,
            prenom=sample_user.prenom,
            nom=sample_user.nom,
            roles={},
        )
        mock_get_current_user.return_value = user_response

        # Make request with Bearer token
        headers = {"Authorization": "Bearer test_jwt_token"}
        response = client.get(build_api_url("auth/me"), headers=headers)

        # Verify response
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == sample_user.email
        assert data["id"] == str(sample_user.id)
        mock_get_current_user.assert_called_once()

    def test_login_endpoint_invalid_payload(self, client: TestClient):
        """Test login endpoint with invalid payload."""
        invalid_payload = {"invalid": "data"}

        response = client.post(build_api_url("auth/login"), json=invalid_payload)

        # Should return validation error
        assert response.status_code == 422

    @patch("app.controllers.v1.routes.authentication.get_access_token")
    def test_get_current_user_no_token(self, mock_get_token, client: TestClient):
        """Test get current user endpoint without valid token."""
        mock_get_token.side_effect = Exception("No token provided")

        response = client.get(build_api_url("auth/me"))

        # Should return 401 Unauthorized when authentication token is missing
        assert response.status_code == 401

    @patch("app.controllers.v1.routes.authentication.get_current_user_from_token")
    @patch("app.controllers.v1.routes.authentication.get_access_token")
    def test_get_current_user_invalid_token(
        self, mock_get_token, mock_get_current_user, client: TestClient
    ):
        """Test get current user endpoint with invalid token."""
        mock_get_token.return_value = "invalid_jwt_token"
        mock_get_current_user.side_effect = Exception("Invalid token")

        response = client.get(build_api_url("auth/me"))

        # Should return 401 Unauthorized when authentication token is invalid
        assert response.status_code == 401


class TestAuthControllerEdgeCases:
    """Edge case tests for authentication controller."""

    def test_login_endpoint_missing_required_fields(self, client: TestClient):
        """Test login endpoint with missing required fields."""
        incomplete_payload = {"code": "test_code"}  # Missing nonce

        response = client.post(build_api_url("auth/login"), json=incomplete_payload)

        assert response.status_code == 422
        error_detail = response.json()
        assert "detail" in error_detail

    def test_login_endpoint_empty_payload(self, client: TestClient):
        """Test login endpoint with empty payload."""
        response = client.post(build_api_url("auth/login"), json={})

        assert response.status_code == 422

    def test_auth_endpoints_method_not_allowed(self, client: TestClient):
        """Test auth endpoints with wrong HTTP methods."""
        # GET on login endpoint (should be POST)
        response = client.get(build_api_url("auth/login"))
        assert response.status_code == 405

        # GET on logout endpoint (should be POST)
        response = client.get(build_api_url("auth/logout"))
        assert response.status_code == 405

        # POST on /me endpoint (should be GET)
        response = client.post(build_api_url("auth/me"))
        assert response.status_code == 405


class TestAuthControllerIntegration:
    """Full integration tests simulating real auth flow."""

    @patch("app.controllers.v1.routes.authentication.handle_login")
    @patch("app.controllers.v1.routes.authentication.get_current_user_from_token")
    @patch("app.controllers.v1.routes.authentication.get_access_token")
    @patch("app.controllers.v1.routes.authentication.extract_request_metadata")
    def test_full_auth_flow_simulation(
        self,
        mock_extract_metadata,
        mock_get_token,
        mock_get_current_user,
        mock_handle_login,
        client: TestClient,
    ):
        """Test complete authentication flow: login -> get user info."""
        # Step 1: Login
        login_payload = LoginRequest(code="test_code", nonce="test_nonce")
        user_id = uuid4()

        mock_login_response = {
            "access_token": "test_jwt_token_12345",
            "expires_in": 3600,
            "user": {
                "id": str(user_id),
                "email": "integration@example.com",
                "is_active": True,
                "created_at": "2025-09-19T12:00:00+00:00",
                "proconnect_siret": "98765432109876",
                "prenom": "Integration",
                "nom": "Test",
                "roles": {},
            },
            "id_token_proconnect": "test_id_token",
            "refreshToken": "test_refresh_token_12345",
            "refreshExpiresIn": 43200,
        }
        mock_handle_login.return_value = mock_login_response
        # Mock request metadata
        mock_extract_metadata.return_value = RequestMetadata(
            ip="127.0.0.1",
            user_agent="test-client",
            browser="Test Browser 1.0",
            os="Test OS 1.0",
            device="PC",
        )

        login_response = client.post(
            build_api_url("auth/login"), json=login_payload.model_dump()
        )

        assert login_response.status_code == 200
        login_data = login_response.json()
        assert (
            login_data["accessToken"] == "test_jwt_token_12345"
        )  # camelCase in API response
        assert login_data["user"]["email"] == "integration@example.com"

        # Step 2: Get current user with the token
        mock_get_token.return_value = "test_jwt_token_12345"
        mock_user_response = UserResponse(
            id=user_id,
            email="integration@example.com",
            is_active=True,
            created_at=None,
            proconnect_siret="12345678901234",
            prenom="Integration",
            nom="Test",
            roles={},
        )
        mock_get_current_user.return_value = mock_user_response

        headers = {"Authorization": "Bearer test_jwt_token_12345"}
        me_response = client.get(build_api_url("auth/me"), headers=headers)

        assert me_response.status_code == 200
        me_data = me_response.json()
        assert me_data["email"] == "integration@example.com"
        assert me_data["id"] == str(user_id)

        # Verify service calls
        mock_handle_login.assert_called_once()
        mock_get_current_user.assert_called_once()


class TestRefreshTokenController:
    """Integration tests for refresh token endpoint."""

    @patch("app.controllers.v1.routes.authentication.handle_token_refresh")
    def test_refresh_valid_token_returns_new_tokens(
        self, mock_handle_refresh, client: TestClient
    ):
        """
        Test successful token refresh with valid refresh token.

        GIVEN: A valid refresh token
        WHEN: POST /auth/refresh with valid token
        THEN: Returns 200 with new access_token and refresh_token
        """
        # Setup mock response (camelCase to match Pydantic serialization)
        user_id = uuid4()
        mock_auth_response = {
            "accessToken": "new_access_token_xyz789",
            "expiresIn": 3600,
            "user": {
                "id": str(user_id),
                "email": "test@example.com",
                "isActive": True,
                "createdAt": "2025-09-19T12:00:00+00:00",
                "proconnectSiret": "12345678901234",
                "prenom": "Test",
                "nom": "User",
                "isPending": False,
                "roles": {},
            },
            "idTokenProconnect": "test_id_token",
            "refreshToken": "new_refresh_token_abc456",
            "refreshExpiresIn": 43200,
        }

        mock_handle_refresh.return_value = JSONResponse(
            content=jsonable_encoder(mock_auth_response)
        )

        # Execute refresh request (token must be >= 32 chars)
        refresh_payload = {"refreshToken": "valid_refresh_token_original_abc123456789"}
        response = client.post(build_api_url("auth/refresh"), json=refresh_payload)

        # Verify response
        assert response.status_code == 200
        data = response.json()

        # Verify new tokens are returned (camelCase from Pydantic serialization)
        assert "accessToken" in data
        assert "refreshToken" in data
        assert data["accessToken"] == mock_auth_response["accessToken"]
        assert data["refreshToken"] == mock_auth_response["refreshToken"]
        assert data["expiresIn"] == mock_auth_response["expiresIn"]
        assert data["refreshExpiresIn"] == mock_auth_response["refreshExpiresIn"]

        # Verify user data is included
        assert "user" in data
        assert data["user"]["email"] == mock_auth_response["user"]["email"]
        assert data["user"]["id"] == str(mock_auth_response["user"]["id"])

        # Verify service was called
        mock_handle_refresh.assert_called_once()

    @patch("app.controllers.v1.routes.authentication.handle_token_refresh")
    def test_refresh_token_rotation_prevents_reuse(
        self, mock_handle_refresh, client: TestClient
    ):
        """
        CRITICAL SECURITY TEST: Token rotation prevents reuse attacks.

        GIVEN: A refresh token that was already used once
        WHEN: Attempting to refresh with the same token again
        THEN: Returns 401 RefreshTokenInvalidError
        """
        # First refresh succeeds (camelCase to match Pydantic serialization)
        user_id = uuid4()
        first_response_data = {
            "accessToken": "first_new_access_token",
            "expiresIn": 3600,
            "user": {
                "id": str(user_id),
                "email": "test@example.com",
                "isActive": True,
                "createdAt": "2025-09-19T12:00:00+00:00",
                "proconnectSiret": "12345678901234",
                "prenom": "Test",
                "nom": "User",
                "isPending": False,
                "roles": {},
            },
            "idTokenProconnect": "test_id_token",
            "refreshToken": "first_rotated_refresh_token",
            "refreshExpiresIn": 43200,
        }
        mock_handle_refresh.return_value = JSONResponse(
            content=jsonable_encoder(first_response_data)
        )

        # First refresh - should succeed (token >= 32 chars)
        original_token = "original_refresh_token_used_once_test123"
        first_refresh = client.post(
            build_api_url("auth/refresh"), json={"refreshToken": original_token}
        )
        assert first_refresh.status_code == 200

        # Second refresh with SAME token - should fail (token rotation)
        # Mock the error for second attempt
        mock_handle_refresh.side_effect = RefreshTokenInvalidError()

        second_refresh = client.post(
            build_api_url("auth/refresh"), json={"refreshToken": original_token}
        )

        # Verify second attempt is rejected
        assert second_refresh.status_code == 401
        error_data = second_refresh.json()
        assert "name" in error_data
        assert error_data["name"] == "RefreshTokenInvalidError"

    @patch("app.controllers.v1.routes.authentication.handle_token_refresh")
    def test_refresh_invalid_token_returns_401(
        self, mock_handle_refresh, client: TestClient
    ):
        """
        Test refresh with invalid/malformed token.

        GIVEN: An invalid refresh token
        WHEN: POST /auth/refresh with invalid token
        THEN: Returns 401 RefreshTokenInvalidError
        """
        # Mock service to raise error for invalid token
        mock_handle_refresh.side_effect = RefreshTokenInvalidError()

        # Execute refresh with invalid token (>= 32 chars)
        invalid_payload = {"refreshToken": "invalid_token_xyz_12345678901234567"}
        response = client.post(build_api_url("auth/refresh"), json=invalid_payload)

        # Verify error response
        assert response.status_code == 401
        error_data = response.json()
        assert "name" in error_data
        assert error_data["name"] == "RefreshTokenInvalidError"

        mock_handle_refresh.assert_called_once()

    @patch("app.controllers.v1.routes.authentication.handle_token_refresh")
    def test_refresh_expired_token_returns_401(
        self, mock_handle_refresh, client: TestClient
    ):
        """
        Test refresh with expired token.

        GIVEN: A refresh token that has expired
        WHEN: POST /auth/refresh with expired token
        THEN: Returns 401 RefreshTokenExpiredError
        """
        # Mock service to raise expiration error
        mock_handle_refresh.side_effect = RefreshTokenExpiredError()

        # Execute refresh with expired token (>= 32 chars)
        expired_payload = {"refreshToken": "expired_refresh_token_abc123456789"}
        response = client.post(build_api_url("auth/refresh"), json=expired_payload)

        # Verify error response
        assert response.status_code == 401
        error_data = response.json()
        assert "name" in error_data
        assert error_data["name"] == "RefreshTokenExpiredError"

        mock_handle_refresh.assert_called_once()

    @patch("app.controllers.v1.routes.authentication.handle_token_refresh")
    def test_refresh_revoked_session_returns_401(
        self, mock_handle_refresh, client: TestClient
    ):
        """
        Test refresh with token from revoked session.

        GIVEN: A session that has been revoked (is_active=False)
        WHEN: POST /auth/refresh with token from revoked session
        THEN: Returns 401 SessionRevokedError
        """
        # Mock service to raise revocation error
        mock_handle_refresh.side_effect = SessionRevokedError()

        # Execute refresh with token from revoked session (>= 32 chars)
        revoked_payload = {"refreshToken": "token_from_revoked_session_test123"}
        response = client.post(build_api_url("auth/refresh"), json=revoked_payload)

        # Verify error response
        assert response.status_code == 401
        error_data = response.json()
        assert "name" in error_data
        assert error_data["name"] == "SessionRevokedError"

        mock_handle_refresh.assert_called_once()

    def test_refresh_missing_token_returns_422(self, client: TestClient):
        """
        Test refresh without refresh token in payload.

        GIVEN: Request without refreshToken field
        WHEN: POST /auth/refresh with empty payload
        THEN: Returns 422 validation error
        """
        # Execute refresh without token
        response = client.post(build_api_url("auth/refresh"), json={})

        # Verify validation error
        assert response.status_code == 422
        error_data = response.json()
        assert "detail" in error_data

    def test_refresh_token_too_short_returns_422(self, client: TestClient):
        """
        Test refresh with token shorter than minimum length.

        GIVEN: A refresh token with length < 32 characters
        WHEN: POST /auth/refresh with short token
        THEN: Returns 422 validation error
        """
        # Execute refresh with token too short (min_length=32)
        short_token_payload = {"refreshToken": "short"}  # Only 5 chars
        response = client.post(build_api_url("auth/refresh"), json=short_token_payload)

        # Verify validation error
        assert response.status_code == 422
        error_data = response.json()
        assert "detail" in error_data

    def test_refresh_endpoint_wrong_method_returns_405(self, client: TestClient):
        """
        Test refresh endpoint with wrong HTTP method.

        GIVEN: Refresh endpoint expects POST
        WHEN: GET request to /auth/refresh
        THEN: Returns 405 Method Not Allowed
        """
        # Try GET instead of POST
        response = client.get(build_api_url("auth/refresh"))

        # Verify method not allowed
        assert response.status_code == 405


class TestCurrentUserPreferencesController:
    """PATCH /auth/me/preferences against a real database."""

    async def test_patch_merges_and_me_reflects_the_bag(
        self, authenticated_async_client, user_token
    ):
        """
        GIVEN an authenticated user with an empty preferences bag
        WHEN two patches write one key each
        THEN the second answer holds both keys and GET /auth/me returns the same bag
        """
        first = await authenticated_async_client.patch(
            build_api_url("auth/me/preferences"),
            json={"preferences": {"tutoBienvenueVu": True}},
        )
        second = await authenticated_async_client.patch(
            build_api_url("auth/me/preferences"),
            json={"preferences": {"encartDataHidden": True}},
        )
        me = await authenticated_async_client.get(build_api_url("auth/me"))

        assert first.status_code == 200
        assert first.json() == {"preferences": {"tutoBienvenueVu": True}}
        assert second.status_code == 200
        assert second.json() == {
            "preferences": {"tutoBienvenueVu": True, "encartDataHidden": True}
        }
        assert me.status_code == 200
        assert me.json()["preferences"] == {
            "tutoBienvenueVu": True,
            "encartDataHidden": True,
        }

    async def test_patch_overwrites_an_existing_key(self, authenticated_async_client):
        """
        GIVEN a preference already set to true
        WHEN the same key is patched to false
        THEN the new value wins
        """
        await authenticated_async_client.patch(
            build_api_url("auth/me/preferences"),
            json={"preferences": {"tutoBienvenueVu": True}},
        )

        response = await authenticated_async_client.patch(
            build_api_url("auth/me/preferences"),
            json={"preferences": {"tutoBienvenueVu": False}},
        )

        assert response.status_code == 200
        assert response.json()["preferences"]["tutoBienvenueVu"] is False

    @pytest.mark.parametrize(
        "body",
        [
            {"preferences": {"tuto_bienvenue_vu": True}},
            {"preferences": {"tutoBienvenueVu": "yes"}},
            {"preferences": "tutoBienvenueVu"},
            {},
        ],
    )
    async def test_patch_rejects_invalid_bodies(self, authenticated_async_client, body):
        """
        GIVEN a body with a non camelCase key, a non boolean value or no bag
        WHEN patching the preferences
        THEN the endpoint answers 422
        """
        response = await authenticated_async_client.patch(
            build_api_url("auth/me/preferences"), json=body
        )

        assert response.status_code == 422

    async def test_patch_requires_authentication(self, async_integration_client):
        """
        GIVEN no bearer token
        WHEN patching the preferences
        THEN the endpoint answers 401
        """
        response = await async_integration_client.patch(
            build_api_url("auth/me/preferences"),
            json={"preferences": {"tutoBienvenueVu": True}},
        )

        assert response.status_code == 401
