"""Integration tests for user-role controller endpoints."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.user import UserNotFoundError
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.schemas.user_role import OrganismePublicTreeNode, UserRolesResponse


class TestBatchAttachUserToOps:
    """Integration tests for POST /user-roles/batch?userId={uuid} endpoint."""

    @pytest.fixture
    def sample_user(self):
        """Sample user for testing."""
        return User(
            id=uuid4(),
            email="test@example.com",
            proconnect_siret="123456789",
            is_active=True,
            is_pending=False,
            prenom="Test",
            nom="User",
        )

    @pytest.fixture
    def sample_op(self):
        """Sample OP for testing."""
        return OrganismePublic(
            id="123456789",
            nom="Test Commune",
            type_op=TypeOpEnum.commune,
        )

    @pytest.fixture
    def sample_op_with_children(self):
        """Sample OP with children for testing."""
        parent = OrganismePublic(
            id="123456789",
            nom="Parent Commune",
            type_op=TypeOpEnum.commune,
        )
        child = OrganismePublic(
            id="987654321",
            nom="Child Commune",
            type_op=TypeOpEnum.commune,
        )
        parent.children = [child]
        return parent

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_user_to_ops_success(
        self,
        mock_attach,
        mock_get_roles,
        admin_authenticated_client: TestClient,
        sample_user,
        sample_op,
    ):
        """Test successful batch attachment to OPs."""

        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=sample_user.id, organismes=[]
        )
        user_id = str(sample_user.id)
        payload = {"role_choices": [{"op_id": str(sample_op.id), "role": "editor"}]}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["userId"] == str(sample_user.id)
        mock_attach.assert_called_once()

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_with_siren_match_includes_children(
        self,
        mock_attach,
        mock_get_roles,
        admin_authenticated_client: TestClient,
        sample_user,
        sample_op_with_children,
    ):
        """Test that children are included when SIREN matches."""
        parent = sample_op_with_children
        child = parent.children[0]

        sample_user.proconnect_siret = parent.siren + "00015"

        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=sample_user.id,
            organismes=[
                OrganismePublicTreeNode(
                    id=parent.id,
                    nom=parent.nom,
                    type_op=parent.type_op,
                    role=RoleEnum.editor,
                    children=[
                        OrganismePublicTreeNode(
                            id=child.id,
                            nom=child.nom,
                            type_op=child.type_op,
                            role=RoleEnum.editor,
                            children=[],
                        )
                    ],
                )
            ],
        )
        user_id = str(sample_user.id)
        payload = {"role_choices": [{"op_id": str(parent.id), "role": "editor"}]}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["organismes"]) == 1  # 1 parent with children nested
        mock_attach.assert_called_once()

    def test_batch_attach_empty_list(
        self,
        admin_authenticated_client: TestClient,
        sample_user,
    ):
        """Test with empty role_choices list - validation error."""
        user_id = str(sample_user.id)
        payload = {"role_choices": []}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        # Empty role_choices should fail validation (422)
        assert response.status_code == 422

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_multiple_ops(
        self,
        mock_attach,
        mock_get_roles,
        admin_authenticated_client: TestClient,
        sample_user,
    ):
        """Test attaching to multiple OPs at once."""
        # op_ids are now SIREN strings (9 digits)
        op1_id = "111111111"
        op2_id = "222222222"

        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=sample_user.id,
            organismes=[
                OrganismePublicTreeNode(
                    id=op1_id,
                    nom="OP1",
                    type_op=TypeOpEnum.commune,
                    role=RoleEnum.editor,
                    children=[],
                ),
                OrganismePublicTreeNode(
                    id=op2_id,
                    nom="OP2",
                    type_op=TypeOpEnum.commune,
                    role=RoleEnum.admin,
                    children=[],
                ),
            ],
        )
        user_id = str(sample_user.id)
        payload = {
            "role_choices": [
                {"op_id": op1_id, "role": "editor"},
                {"op_id": op2_id, "role": "admin"},
            ]
        }

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["organismes"]) == 2
        mock_attach.assert_called_once()

    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_user_not_found(
        self,
        mock_attach,
        admin_authenticated_client: TestClient,
    ):
        """Test 404 when user doesn't exist."""
        mock_attach.side_effect = UserNotFoundError("User not found", status_code=404)
        user_id = str(uuid4())
        # Valid SIREN format (9 digits)
        payload = {"role_choices": [{"op_id": "U23456789", "role": "editor"}]}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 404

    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_op_not_found(
        self,
        mock_attach,
        admin_authenticated_client: TestClient,
        sample_user,
    ):
        """Test 404 when any OP ID doesn't exist."""
        mock_attach.side_effect = OrganismePublicNotFoundError(op_id="999999999")
        user_id = str(sample_user.id)
        # Valid SIREN format (9 digits)
        payload = {"role_choices": [{"op_id": "999999999", "role": "editor"}]}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 404

    def test_batch_attach_invalid_uuid(
        self,
        admin_authenticated_client: TestClient,
    ):
        """Test validation error for invalid UUID."""
        invalid_id = "not-a-uuid"
        payload = {"role_choices": [{"op_id": "123456789", "role": "editor"}]}

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={invalid_id}",
            json=payload,
        )

        assert response.status_code == 422

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_deduplicates_ids(
        self,
        mock_attach,
        mock_get_roles,
        admin_authenticated_client: TestClient,
        sample_user,
    ):
        """Test that duplicate OP IDs in payload are handled correctly."""
        # op_id is now a SIREN string
        op_id = "333333333"

        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=sample_user.id,
            organismes=[
                OrganismePublicTreeNode(
                    id=op_id,
                    nom="Test OP",
                    type_op=TypeOpEnum.commune,
                    role=RoleEnum.editor,
                    children=[],
                )
            ],
        )
        user_id = str(sample_user.id)
        # Send duplicate entries with same op_id but same role
        payload = {
            "role_choices": [
                {"op_id": op_id, "role": "editor"},
                {"op_id": op_id, "role": "editor"},
                {"op_id": op_id, "role": "editor"},
            ]
        }

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 200
        mock_attach.assert_called_once()

    @patch(
        "app.controllers.v1.routes.user_role.get_user_roles_service",
        new_callable=AsyncMock,
    )
    @patch(
        "app.controllers.v1.routes.user_role.attach_user_to_ops_batch",
        new_callable=AsyncMock,
    )
    def test_batch_attach_accepts_temporary_siren_format(
        self,
        mock_attach,
        mock_get_roles,
        admin_authenticated_client: TestClient,
        sample_user,
    ):
        """
        Test that both standard (9 digits) and temporary (U + 8 digits) SIREN formats are accepted.

        GIVEN: Valid payload with both SIREN formats
        WHEN: Batch attaching user to OPs
        THEN: Both formats are accepted and the operation succeeds
        """
        standard_siren = "123456789"
        temporary_siren = "U12345678"

        mock_attach.return_value = None
        mock_get_roles.return_value = UserRolesResponse(
            user_id=sample_user.id,
            organismes=[
                OrganismePublicTreeNode(
                    id=standard_siren,
                    nom="Standard SIREN OP",
                    type_op=TypeOpEnum.commune,
                    role=RoleEnum.editor,
                    children=[],
                ),
                OrganismePublicTreeNode(
                    id=temporary_siren,
                    nom="Temporary SIREN OP",
                    type_op=TypeOpEnum.commune,
                    role=RoleEnum.admin,
                    children=[],
                ),
            ],
        )
        user_id = str(sample_user.id)
        payload = {
            "role_choices": [
                {"op_id": standard_siren, "role": "editor"},
                {"op_id": temporary_siren, "role": "admin"},
            ]
        }

        response = admin_authenticated_client.post(
            f"/api/v1/user-roles/batch?userId={user_id}",
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["organismes"]) == 2
        mock_attach.assert_called_once()
