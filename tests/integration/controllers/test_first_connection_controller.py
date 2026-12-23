"""Integration tests for POST /user-roles/first-connection CGU acceptance."""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.models.user import User
from app.schemas.user_role import UserRolesResponse


class TestFirstConnectionCguAcceptance:
    """CGU acceptance gating on the first-connection activation endpoint."""

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch("app.controllers.v1.routes.user_role.accept_cgu")
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_op_first_connection",
        new_callable=AsyncMock,
    )
    @patch("app.controllers.v1.routes.user_role.get_user_by_id", new_callable=AsyncMock)
    def test_first_connection_with_cgu_accepted_activates_user(
        self,
        mock_get_user,
        mock_attach,
        mock_accept_cgu,
        mock_get_roles,
        authenticated_client: TestClient,
        new_user: User,
    ):
        """
        GIVEN a pending user accepting the CGU
        WHEN POST /user-roles/first-connection with cguAccepted=true
        THEN the request succeeds and CGU acceptance is recorded
        """
        new_user.is_pending = True
        new_user.is_active = False
        mock_get_user.return_value = new_user
        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=new_user.id, organismes=[]
        )
        payload = {
            "roleChoice": {"opId": "123456789", "role": "admin"},
            "cguAccepted": True,
        }

        response = authenticated_client.post(
            f"/api/v1/user-roles/first-connection?userId={new_user.id}",
            json=payload,
        )

        assert response.status_code == 200
        mock_attach.assert_called_once()
        mock_accept_cgu.assert_called_once_with(new_user)

    @patch("app.controllers.v1.routes.user_role.accept_cgu")
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_op_first_connection",
        new_callable=AsyncMock,
    )
    @patch("app.controllers.v1.routes.user_role.get_user_by_id", new_callable=AsyncMock)
    def test_first_connection_without_cgu_is_rejected(
        self,
        mock_get_user,
        mock_attach,
        mock_accept_cgu,
        authenticated_client: TestClient,
        new_user: User,
    ):
        """
        GIVEN a pending user refusing the CGU
        WHEN POST /user-roles/first-connection with cguAccepted=false
        THEN the request is rejected (422) and the account is never touched
        """
        payload = {
            "roleChoice": {"opId": "123456789", "role": "admin"},
            "cguAccepted": False,
        }

        response = authenticated_client.post(
            f"/api/v1/user-roles/first-connection?userId={new_user.id}",
            json=payload,
        )

        assert response.status_code == 422
        mock_attach.assert_not_called()
        mock_accept_cgu.assert_not_called()

    @patch("app.controllers.v1.routes.user_role.accept_cgu")
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_op_first_connection",
        new_callable=AsyncMock,
    )
    @patch("app.controllers.v1.routes.user_role.get_user_by_id", new_callable=AsyncMock)
    def test_first_connection_with_cgu_omitted_is_rejected(
        self,
        mock_get_user,
        mock_attach,
        mock_accept_cgu,
        authenticated_client: TestClient,
        new_user: User,
    ):
        """
        GIVEN a pending user omitting the CGU field
        WHEN POST /user-roles/first-connection without cguAccepted
        THEN the request is rejected (422) since acceptance defaults to false
        """
        payload = {"roleChoice": {"opId": "123456789", "role": "admin"}}

        response = authenticated_client.post(
            f"/api/v1/user-roles/first-connection?userId={new_user.id}",
            json=payload,
        )

        assert response.status_code == 422
        mock_attach.assert_not_called()
        mock_accept_cgu.assert_not_called()
