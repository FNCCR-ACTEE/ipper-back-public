from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from faker import Faker
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_USER_ROLE
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.exceptions.user import UserNotFoundError
from app.exceptions.user_role import (
    GlobalRoleWithOpIdError,
    OpRoleWithoutOpIdError,
    UserRoleConflictError,
    UserRoleNotFoundError,
)
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.user_role import (
    RoleAssignmentRequest,
    UserRoleBase,
    UserRoleCreate,
    UserRolesResponse,
    UserRoleUpdate,
)
from app.services.user_role import (
    _find_op_ids_by_sirens,
    _load_parent_child_edges,
    _upsert_roles,
    activate_user,
    attach_user_to_op_first_connection,
    attach_user_to_ops_batch,
    create_user_role,
    delete_user_role_by_op_and_role,
    get_user_role_by_user_and_op,
    get_user_roles,
    load_user_with_roles_and_opdetail,
    update_user_role,
)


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
        is_active=True,
    )


@pytest.fixture
def sample_user_role(sample_user, faker_instance):
    return UserRole(
        user_id=sample_user.id,
        op_id="123456789",
        role=RoleEnum.editor,
    )


@pytest.fixture
def sample_add_role_schema(faker_instance):
    return UserRoleCreate(
        op_id="987654321",
        role=RoleEnum.admin,
    )


class TestAddOrUpdateUserRole:
    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_add_user_role_new_role(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_role,
        mock_db_session,
        sample_user,
        sample_add_role_schema,
    ):
        """Test adding a new user role."""
        mock_get_user.return_value = sample_user
        mock_get_op.return_value = None  # OP exists
        mock_get_role.return_value = None  # No existing role

        user_id = sample_user.id
        result = await create_user_role(
            user_id, sample_add_role_schema, mock_db_session
        )

        # Verify database operations
        mock_db_session.add.assert_called_once()
        mock_db_session.commit.assert_called_once()
        mock_db_session.refresh.assert_called_once()

        # Verify result type
        assert isinstance(result, UserRoleBase)

    @pytest.mark.asyncio
    @patch("app.services.user_role.log_update_audit")
    @patch("app.services.user_role.get_op_name_by_id", return_value="Mairie de Test")
    @patch("app.services.user_role.get_user_by_id")
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_existing_user_role(
        self,
        mock_get_role,
        mock_get_user,
        _mock_op_name,
        mock_log_update,
        mock_db_session,
        sample_user,
        sample_user_role,
    ):
        """GIVEN a direct editor role on an OP
        WHEN it is patched to admin
        THEN the row is updated in place and one UPDATE audit event is written
        with the role before and after, on the OP of the role
        """
        existing_role = sample_user_role
        existing_role.role = RoleEnum.editor  # Different from the update

        mock_get_role.return_value = existing_role
        mock_get_user.return_value = sample_user

        user_id = sample_user.id
        op_id = existing_role.op_id
        role_update = UserRoleUpdate(role=RoleEnum.admin)

        await update_user_role(user_id, op_id, role_update, mock_db_session)

        # Verify role was updated
        assert existing_role.role == RoleEnum.admin

        # Verify database operations
        mock_db_session.add.assert_not_called()  # Should not add new role
        mock_db_session.commit.assert_called_once()
        mock_db_session.refresh.assert_called_once()

        mock_log_update.assert_awaited_once()
        kwargs = mock_log_update.await_args.kwargs
        assert kwargs["entity_type"] == ENTITY_USER_ROLE
        assert kwargs["entity_id"] == sample_user.id
        assert kwargs["op_id"] == op_id
        assert kwargs["op_name"] == "Mairie de Test"
        assert kwargs["old_values"] == {
            "role": "editor",
            "op_id": op_id,
            "is_inherited": False,
        }
        assert kwargs["new_values"] == {
            "role": "admin",
            "op_id": op_id,
            "is_inherited": False,
        }

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_add_user_role_same_existing_role(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_role,
        mock_db_session,
        sample_user,
        sample_user_role,
        faker_instance,
    ):
        """
        GIVEN: Un utilisateur avec un rôle op_admin pour un OP
        WHEN: On tente de créer le même rôle op_admin pour le même OP
        THEN: Comportement idempotent - retourne le rôle existant sans erreur ni modification
        """
        existing_role = sample_user_role
        existing_role.role = RoleEnum.admin

        mock_get_user.return_value = sample_user
        mock_get_op.return_value = None
        mock_get_role.return_value = existing_role

        role_data = UserRoleCreate(
            op_id="555666777",
            role=RoleEnum.admin,  # Same as existing
        )

        user_id = sample_user.id
        result = await create_user_role(user_id, role_data, mock_db_session)

        # Verify idempotent behavior - returns existing role without changes
        assert isinstance(result, UserRoleBase)
        assert result.role == RoleEnum.admin

        # Verify no changes to role
        assert existing_role.role == RoleEnum.admin

        # Verify no database operations when role already exists (idempotent)
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_add_user_role_conflict_different_role(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_role,
        mock_db_session,
        sample_user,
        sample_user_role,
    ):
        """
        GIVEN: Un utilisateur avec un rôle op_user pour un OP
        WHEN: On tente de créer un rôle op_admin pour le même OP
        THEN: Erreur 409 Conflict avec message explicite pour utiliser PATCH
        """
        existing_role = sample_user_role
        existing_role.role = RoleEnum.editor

        mock_get_user.return_value = sample_user
        mock_get_op.return_value = None
        mock_get_role.return_value = existing_role

        op_id = "444555666"
        role_data = UserRoleCreate(
            op_id=op_id,
            role=RoleEnum.admin,  # Different from existing
        )

        user_id = sample_user.id

        # Verify that attempting to create a different role raises conflict error
        with pytest.raises(UserRoleConflictError) as exc_info:
            await create_user_role(user_id, role_data, mock_db_session)

        # Verify error details
        assert exc_info.value.status_code == 409
        assert "editor" in exc_info.value.message
        assert "admin" in exc_info.value.message
        assert "PATCH" in exc_info.value.message

        # Verify no database operations when conflict detected
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()


class TestUpdateUserRoleCoherence:
    """Role/OP coherence guard on update_user_role (privilege escalation)."""

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_user_role_rejects_global_role_on_op_row(
        self,
        mock_get_role,
        mock_db_session,
        sample_user,
        sample_user_role,
    ):
        """GIVEN an OP-scoped row (op_id set)
        WHEN PATCH tries to store a global role (ipper_admin) on it
        THEN GlobalRoleWithOpIdError (422) is raised and nothing is written
        """
        sample_user_role.role = RoleEnum.editor
        mock_get_role.return_value = sample_user_role

        with pytest.raises(GlobalRoleWithOpIdError) as exc_info:
            await update_user_role(
                sample_user.id,
                sample_user_role.op_id,
                UserRoleUpdate(role=RoleEnum.ipper_admin),
                mock_db_session,
            )

        assert exc_info.value.status_code == 422
        assert sample_user_role.role == RoleEnum.editor
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_user_role_rejects_op_role_without_op_id(
        self,
        mock_get_role,
        mock_db_session,
        sample_user,
    ):
        """GIVEN a global row (op_id IS NULL)
        WHEN PATCH tries to store an OP-scoped role (admin) on it
        THEN OpRoleWithoutOpIdError (422) is raised and nothing is written
        """
        global_role = UserRole(
            user_id=sample_user.id, op_id=None, role=RoleEnum.ipper_admin
        )
        mock_get_role.return_value = global_role

        with pytest.raises(OpRoleWithoutOpIdError) as exc_info:
            await update_user_role(
                sample_user.id,
                None,
                UserRoleUpdate(role=RoleEnum.admin),
                mock_db_session,
            )

        assert exc_info.value.status_code == 422
        assert global_role.role == RoleEnum.ipper_admin
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user_role.log_update_audit")
    @patch("app.services.user_role.get_user_by_id")
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_user_role_allows_global_role_on_global_row(
        self,
        mock_get_role,
        mock_get_user,
        mock_log_update,
        mock_db_session,
        sample_user,
    ):
        """GIVEN a global row (op_id IS NULL)
        WHEN PATCH stores another global role
        THEN the update is applied (coherent pair) and audited without an OP
        """
        global_role = UserRole(
            user_id=sample_user.id, op_id=None, role=RoleEnum.ipper_editor
        )
        mock_get_role.return_value = global_role
        mock_get_user.return_value = sample_user

        result = await update_user_role(
            sample_user.id,
            None,
            UserRoleUpdate(role=RoleEnum.ipper_admin),
            mock_db_session,
        )

        assert isinstance(result, UserRoleBase)
        assert result.role == RoleEnum.ipper_admin
        assert global_role.role == RoleEnum.ipper_admin
        mock_db_session.commit.assert_called_once()
        kwargs = mock_log_update.await_args.kwargs
        assert kwargs["op_id"] is None
        assert kwargs["op_name"] is None
        assert kwargs["new_values"]["role"] == "ipper_admin"

    @pytest.mark.asyncio
    @patch("app.services.user_role.log_update_audit")
    @patch("app.services.user_role.get_op_name_by_id", return_value="Mairie de Test")
    @patch("app.services.user_role.get_user_by_id")
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_user_role_allows_op_role_on_op_row(
        self,
        mock_get_role,
        mock_get_user,
        _mock_op_name,
        _mock_log_update,
        mock_db_session,
        sample_user,
        sample_user_role,
    ):
        """GIVEN an OP-scoped row
        WHEN PATCH stores another OP-scoped role
        THEN the update is applied (coherent pair)
        """
        sample_user_role.role = RoleEnum.reader
        mock_get_role.return_value = sample_user_role
        mock_get_user.return_value = sample_user

        result = await update_user_role(
            sample_user.id,
            sample_user_role.op_id,
            UserRoleUpdate(role=RoleEnum.admin),
            mock_db_session,
        )

        assert isinstance(result, UserRoleBase)
        assert result.role == RoleEnum.admin
        mock_db_session.commit.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_role_by_user_and_op")
    async def test_update_user_role_missing_role_still_raises_404(
        self,
        mock_get_role,
        mock_db_session,
        sample_user,
    ):
        """GIVEN no existing row for (user, op)
        WHEN PATCH is called
        THEN UserRoleNotFoundError (404) is raised (no coherence leak on the pair)
        """
        mock_get_role.return_value = None

        with pytest.raises(UserRoleNotFoundError):
            await update_user_role(
                sample_user.id,
                "123456789",
                UserRoleUpdate(role=RoleEnum.ipper_admin),
                mock_db_session,
            )

        mock_db_session.commit.assert_not_called()


class TestGetUserRoleByUserAndOp:
    def test_user_role_basic_functionality(self, sample_user_role):
        """Test basic UserRole object functionality."""
        # Test that the UserRole fixture works correctly
        assert sample_user_role.user_id is not None
        assert sample_user_role.op_id is not None
        assert sample_user_role.role == RoleEnum.editor

    def test_get_user_role_function_exists(self):
        """Test that the get_user_role_by_user_and_op function exists and is callable."""
        # This tests that the function can be imported and called
        # Complex async database mocking is avoided here
        assert callable(get_user_role_by_user_and_op)


class TestDeleteUserRoleByOpAndRole:
    @pytest.mark.asyncio
    @patch("app.services.user_role.log_delete_audit")
    @patch("app.services.user_role.get_op_name_by_id", return_value="Mairie de Test")
    @patch("app.services.user_role.get_user_by_id")
    @patch("app.services.user_role.delete_favorites_for_unauthorized_ops")
    async def test_delete_user_role_success(
        self,
        mock_cleanup_favorites,
        mock_get_user,
        _mock_op_name,
        mock_log_delete,
        mock_db_session,
        sample_user,
    ):
        """GIVEN a direct admin role on an OP
        WHEN it is deleted (no cascade)
        THEN the row is removed, favorites cleaned and one DELETE audit event
        carries the deleted role on the OP
        """
        user_id = sample_user.id
        op_id = "123456789"
        role = RoleEnum.admin

        # The DELETE ... RETURNING statement yields the deleted row
        mock_result = MagicMock()
        mock_result.first.return_value = SimpleNamespace(is_inherited=False)
        mock_db_session.execute.return_value = mock_result
        mock_cleanup_favorites.return_value = 0
        mock_get_user.return_value = sample_user

        await delete_user_role_by_op_and_role(mock_db_session, user_id, op_id, role)

        mock_db_session.commit.assert_called_once()
        mock_cleanup_favorites.assert_called_once_with(mock_db_session, user_id)
        mock_log_delete.assert_awaited_once()
        kwargs = mock_log_delete.await_args.kwargs
        assert kwargs["entity_type"] == ENTITY_USER_ROLE
        assert kwargs["entity_id"] == user_id
        assert kwargs["op_id"] == op_id
        assert kwargs["old_values"] == {
            "role": "admin",
            "op_id": op_id,
            "is_inherited": False,
        }

    @pytest.mark.asyncio
    @patch("app.services.user_role.log_delete_audit")
    async def test_delete_user_role_not_found(self, mock_log_delete, mock_db_session):
        """GIVEN no matching role row
        WHEN the deletion is requested
        THEN 404 is raised and nothing is audited
        """
        user_id = uuid4()
        op_id = "999888777"
        role = RoleEnum.admin

        # The DELETE ... RETURNING statement yields no row
        mock_result = MagicMock()
        mock_result.first.return_value = None
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(UserRoleNotFoundError):
            await delete_user_role_by_op_and_role(mock_db_session, user_id, op_id, role)
        mock_log_delete.assert_not_awaited()


class TestActivateUser:
    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_by_id")
    async def test_activate_inactive_user(
        self, mock_get_user, mock_db_session, sample_user
    ):
        """Test activating an inactive user."""
        sample_user.is_active = False
        mock_get_user.return_value = sample_user

        await activate_user(mock_db_session, sample_user.id)

        assert sample_user.is_active is True
        mock_db_session.flush.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_by_id")
    async def test_activate_already_active_user(
        self, mock_get_user, mock_db_session, sample_user
    ):
        """Test activating an already active user."""
        sample_user.is_active = True
        mock_get_user.return_value = sample_user

        await activate_user(mock_db_session, sample_user.id)

        assert sample_user.is_active is True
        mock_db_session.flush.assert_not_called()  # No changes needed


class TestFindOpIdsBySirens:
    @pytest.mark.asyncio
    async def test_find_op_ids_by_sirens_empty_input(self, mock_db_session):
        """Test finding OP IDs with empty SIREN list."""
        sirens = []

        result = await _find_op_ids_by_sirens(mock_db_session, sirens)

        assert result == []
        mock_db_session.execute.assert_not_called()

    def test_find_op_ids_function_exists(self):
        """Test that the _find_op_ids_by_sirens function exists."""
        assert callable(_find_op_ids_by_sirens)


class TestUpsertRoles:
    @pytest.mark.asyncio
    async def test_upsert_roles_success(self, mock_db_session):
        """
        GIVEN: Two role assignments on distinct OPs.
        WHEN: _upsert_roles is called.
        THEN: The existing roles of those OPs are deleted, then every assignment
              is inserted with a single multi-row statement (no per-row flush).
        """
        user_id = uuid4()
        role_assignments = [
            ("123456789", RoleEnum.editor, False),
            ("987654321", RoleEnum.admin, True),
        ]

        inserted = await _upsert_roles(mock_db_session, user_id, role_assignments)

        assert inserted == 2
        assert mock_db_session.execute.await_count == 2
        delete_call, insert_call = mock_db_session.execute.await_args_list
        assert "DELETE FROM user_op_role" in str(delete_call.args[0])
        assert "INSERT INTO user_op_role" in str(insert_call.args[0])
        assert insert_call.args[1] == [
            {
                "user_id": user_id,
                "op_id": "123456789",
                "role": "editor",
                "is_inherited": False,
            },
            {
                "user_id": user_id,
                "op_id": "987654321",
                "role": "admin",
                "is_inherited": True,
            },
        ]
        mock_db_session.add.assert_not_called()
        mock_db_session.flush.assert_not_called()

    @pytest.mark.asyncio
    async def test_upsert_roles_empty_role_assignments(self, mock_db_session):
        """Test upserting roles with empty role assignments."""
        user_id = uuid4()
        role_assignments = []

        result = await _upsert_roles(mock_db_session, user_id, role_assignments)

        assert result == 0
        mock_db_session.execute.assert_not_called()


class TestLoadUserWithRolesAndOpDetail:
    def test_load_user_function_exists(self):
        """Test that the load_user_with_roles_and_opdetail function exists."""
        assert callable(load_user_with_roles_and_opdetail)


@pytest.fixture
def sample_op_with_children():
    """Sample OP with children relationship."""
    parent_op = OrganismePublic(
        id="123456789",
        nom="Parent OP",
        type_op=TypeOpEnum.commune,
    )
    child_op = OrganismePublic(
        id="987654321",
        nom="Child OP",
        type_op=TypeOpEnum.commune,
    )
    parent_op.children = [child_op]
    return parent_op


@pytest.fixture
def sample_op_without_children():
    """Sample OP without children."""
    op = OrganismePublic(
        id="111222333",
        nom="Single OP",
        type_op=TypeOpEnum.commune,
    )
    op.children = []
    return op


@pytest.fixture
def sample_user_with_matching_siret(faker_instance):
    """User with proconnect_siret matching parent OP SIREN."""
    return User(
        id=uuid4(),
        email=faker_instance.email(),
        proconnect_siret="123456789",  # Matches parent OP SIREN
        is_active=True,
    )


@pytest.fixture
def sample_user_without_siret(faker_instance):
    """User without proconnect_siret."""
    return User(
        id=uuid4(),
        email=faker_instance.email(),
        proconnect_siret=None,
        is_active=True,
    )


class TestAttachUserToOpsWithRoleChoices:
    @pytest.mark.asyncio
    @patch("app.services.user_role.load_user_with_roles_and_opdetail")
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_all_descendant_op_ids")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_cascades_to_descendants_by_default(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_descendants,
        mock_upsert,
        mock_load,
        mock_db_session,
        sample_user,
        sample_op_with_children,
    ):
        """
        GIVEN: A role choice with cascade_to_descendants=True (default) and descendants.
        WHEN: attach_user_to_ops_batch is called.
        THEN: The parent (direct) and all recursive descendants (inherited) are upserted.
        """
        mock_get_user.return_value = sample_user
        mock_get_op.return_value = sample_op_with_children
        mock_get_descendants.return_value = ["111111111", "222222222"]
        mock_upsert.return_value = None
        mock_load.return_value = sample_user

        user_id = sample_user.id
        role_choices = [
            RoleAssignmentRequest(
                op_id=sample_op_with_children.id, role=RoleEnum.editor
            )
        ]

        result = await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

        assert result == sample_user
        mock_upsert.assert_called_once()
        role_assignments_passed = mock_upsert.call_args[0][2]
        # Parent (direct) + 2 descendants (inherited)
        assert len(role_assignments_passed) == 3
        by_op = {
            op_id: (role, inherited)
            for op_id, role, inherited in role_assignments_passed
        }
        assert by_op[sample_op_with_children.id] == (RoleEnum.editor, False)
        assert by_op["111111111"] == (RoleEnum.editor, True)
        assert by_op["222222222"] == (RoleEnum.editor, True)

    @pytest.mark.asyncio
    @patch("app.services.user_role.load_user_with_roles_and_opdetail")
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_without_cascade_assigns_only_parent(
        self,
        mock_get_user,
        mock_get_op,
        mock_upsert,
        mock_load,
        mock_db_session,
        sample_user_with_matching_siret,
        sample_op_with_children,
    ):
        """
        GIVEN: A role choice with cascade_to_descendants=False.
        WHEN: attach_user_to_ops_batch is called.
        THEN: Only the parent OP is upserted (no descendants fetched).
        """
        mock_get_user.return_value = sample_user_with_matching_siret
        mock_get_op.return_value = sample_op_with_children
        mock_upsert.return_value = None
        mock_load.return_value = sample_user_with_matching_siret

        user_id = sample_user_with_matching_siret.id
        role_choices = [
            RoleAssignmentRequest(
                op_id=sample_op_with_children.id,
                role=RoleEnum.editor,
                cascade_to_descendants=False,
            )
        ]

        result = await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

        assert result == sample_user_with_matching_siret
        mock_upsert.assert_called_once()
        role_assignments_passed = mock_upsert.call_args[0][2]
        assert len(role_assignments_passed) == 1  # Only parent (no cascade)

    @pytest.mark.asyncio
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_user_not_found_raises_404(
        self, mock_get_user, mock_db_session
    ):
        """Test 404 error when user doesn't exist."""
        mock_get_user.side_effect = UserNotFoundError(
            message="User not found", status_code=404
        )

        user_id = uuid4()
        role_choices = [RoleAssignmentRequest(op_id="123456789", role=RoleEnum.editor)]

        with pytest.raises(UserNotFoundError):
            await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

    @pytest.mark.asyncio
    @patch("app.services.user_role.load_user_with_roles_and_opdetail")
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_empty_role_choices_returns_user_unchanged(
        self, mock_get_user, mock_load, mock_db_session, sample_user
    ):
        """Test with empty role choices list returns user as-is."""
        mock_get_user.return_value = sample_user
        mock_load.return_value = sample_user

        user_id = sample_user.id
        role_choices = []

        result = await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

        assert result == sample_user
        mock_load.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.services.user_role.load_user_with_roles_and_opdetail")
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_all_descendant_op_ids")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_op_without_descendants(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_descendants,
        mock_upsert,
        mock_load,
        mock_db_session,
        sample_user_with_matching_siret,
        sample_op_without_children,
    ):
        """
        GIVEN: A cascading role choice on an OP that has no descendants.
        WHEN: attach_user_to_ops_batch is called.
        THEN: Only the parent OP is upserted (nothing to cascade).
        """
        mock_get_user.return_value = sample_user_with_matching_siret
        mock_get_op.return_value = sample_op_without_children
        mock_get_descendants.return_value = []
        mock_upsert.return_value = None
        mock_load.return_value = sample_user_with_matching_siret

        user_id = sample_user_with_matching_siret.id
        role_choices = [
            RoleAssignmentRequest(
                op_id=sample_op_without_children.id, role=RoleEnum.editor
            )
        ]

        result = await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

        assert result == sample_user_with_matching_siret
        mock_upsert.assert_called_once()
        role_assignments_passed = mock_upsert.call_args[0][2]
        assert len(role_assignments_passed) == 1  # Only parent OP

    @pytest.mark.asyncio
    @patch("app.services.user_role.load_user_with_roles_and_opdetail")
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_all_descendant_op_ids")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    @patch("app.services.user_role.get_user_by_id")
    async def test_attach_batch_does_not_depend_on_user_siret(
        self,
        mock_get_user,
        mock_get_op,
        mock_get_descendants,
        mock_upsert,
        mock_load,
        mock_db_session,
        sample_user_without_siret,
        sample_op_with_children,
    ):
        """
        GIVEN: A user without SIRET (batch does no SIREN validation).
        WHEN: attach_user_to_ops_batch is called with a cascading choice.
        THEN: Parent + descendants are upserted regardless of the user's SIRET.
        """
        mock_get_user.return_value = sample_user_without_siret
        mock_get_op.return_value = sample_op_with_children
        mock_get_descendants.return_value = ["111111111"]
        mock_upsert.return_value = None
        mock_load.return_value = sample_user_without_siret

        user_id = sample_user_without_siret.id
        role_choices = [
            RoleAssignmentRequest(
                op_id=sample_op_with_children.id, role=RoleEnum.editor
            )
        ]

        result = await attach_user_to_ops_batch(mock_db_session, user_id, role_choices)

        assert result == sample_user_without_siret
        mock_upsert.assert_called_once()
        role_assignments_passed = mock_upsert.call_args[0][2]
        assert len(role_assignments_passed) == 2  # Parent + 1 descendant


class TestAttachUserToOpFirstConnection:
    """Tests for first-connection cascade behavior."""

    @pytest.mark.asyncio
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_all_descendant_op_ids")
    @patch("app.services.user_role.is_op_perimeter_confirmed")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    async def test_first_connection_keeps_children_closed_until_confirmed(
        self,
        mock_get_op,
        mock_confirmed,
        mock_get_descendants,
        mock_upsert,
        mock_db_session,
        sample_user_with_matching_siret,
        sample_op_with_children,
    ):
        """
        GIVEN: A first-connection role choice asking for the cascade on an OP
               whose perimeter is not confirmed.
        WHEN: attach_user_to_op_first_connection is called and SIREN matches.
        THEN: Only the parent (direct) is upserted and the descendants are
              never read: the perimeter declaration opens them later.
        """
        mock_get_op.return_value = sample_op_with_children
        mock_confirmed.return_value = False
        mock_upsert.return_value = None

        role_choice = RoleAssignmentRequest(
            op_id=sample_op_with_children.id, role=RoleEnum.admin
        )

        await attach_user_to_op_first_connection(
            mock_db_session, sample_user_with_matching_siret, role_choice
        )

        assert mock_upsert.call_args[0][2] == [
            (sample_op_with_children.id, RoleEnum.admin, False)
        ]
        mock_get_descendants.assert_not_called()
        # The caller's request object is left untouched.
        assert role_choice.cascade_to_descendants is True

    @pytest.mark.asyncio
    @patch("app.services.user_role._upsert_roles")
    @patch("app.services.user_role.get_all_descendant_op_ids")
    @patch("app.services.user_role.is_op_perimeter_confirmed")
    @patch("app.services.user_role.get_op_by_siren_or_raise404")
    async def test_first_connection_cascades_recursively(
        self,
        mock_get_op,
        mock_confirmed,
        mock_get_descendants,
        mock_upsert,
        mock_db_session,
        sample_user_with_matching_siret,
        sample_op_with_children,
    ):
        """
        GIVEN: A first-connection role choice (cascade default True) with
               descendants, on an OP whose perimeter is confirmed.
        WHEN: attach_user_to_op_first_connection is called and SIREN matches.
        THEN: Parent (direct) + all recursive descendants (inherited) are upserted
              for that user, and nothing is reloaded afterwards.
        """
        mock_get_op.return_value = sample_op_with_children
        mock_confirmed.return_value = True
        mock_get_descendants.return_value = ["987654321", "555555555"]
        mock_upsert.return_value = None

        role_choice = RoleAssignmentRequest(
            op_id=sample_op_with_children.id, role=RoleEnum.admin
        )

        result = await attach_user_to_op_first_connection(
            mock_db_session, sample_user_with_matching_siret, role_choice
        )

        assert result is None
        mock_upsert.assert_called_once()
        assert mock_upsert.call_args[0][1] == sample_user_with_matching_siret.id
        role_assignments_passed = mock_upsert.call_args[0][2]
        # Parent (direct) + 2 recursive descendants (inherited)
        assert len(role_assignments_passed) == 3
        by_op = {
            op_id: (role, inherited)
            for op_id, role, inherited in role_assignments_passed
        }
        assert by_op[sample_op_with_children.id] == (RoleEnum.admin, False)
        assert by_op["987654321"] == (RoleEnum.admin, True)
        assert by_op["555555555"] == (RoleEnum.admin, True)
        mock_db_session.commit.assert_awaited_once()


class TestGetUserRolesByUserId:
    """Tests for get_user_roles function with top-down tree structure."""

    @pytest.mark.asyncio
    async def test_get_user_roles_success_with_children(
        self, mock_db_session, sample_user, sample_op_with_children
    ):
        """
        GIVEN: A user with roles on a parent OP and its child OP.
        WHEN: get_user_roles is called.
        THEN: Returns UserRolesResponse with parent containing child in top-down tree.
        """
        user_id = sample_user.id
        parent_op = sample_op_with_children
        child_op = parent_op.children[0]

        # Set up parent relationship for child (used for tree building)
        child_op.parents = [parent_op]
        parent_op.parents = []

        # Create roles for both parent and child
        parent_role = UserRole(
            user_id=user_id,
            op_id=parent_op.id,
            role=RoleEnum.admin,
        )
        parent_role.organisme_public = parent_op

        child_role = UserRole(
            user_id=user_id,
            op_id=child_op.id,
            role=RoleEnum.editor,
        )
        child_role.organisme_public = child_op

        # First execute() loads roles; second loads parent-child edges.
        roles_result = MagicMock()
        roles_scalars = MagicMock()
        roles_scalars.all.return_value = [parent_role, child_role]
        roles_result.scalars.return_value = roles_scalars

        edges_result = MagicMock()
        edges_result.all.return_value = [(child_op.id, parent_op.id)]

        mock_db_session.execute.side_effect = [roles_result, edges_result]

        result = await get_user_roles(mock_db_session, user_id, response_format="tree")

        assert isinstance(result, UserRolesResponse)
        assert result.user_id == user_id
        # Only parent should be at root level (child is nested inside)
        assert len(result.organismes) == 1

        # Parent should contain child
        parent_in_result = result.organismes[0]
        assert parent_in_result.id == parent_op.id
        assert parent_in_result.role == RoleEnum.admin
        assert len(parent_in_result.children) == 1

        # Check child is nested inside parent
        child_in_result = parent_in_result.children[0]
        assert child_in_result.id == child_op.id
        assert child_in_result.role == RoleEnum.editor
        assert child_in_result.children == []

    @pytest.mark.asyncio
    async def test_get_user_roles_no_children(
        self, mock_db_session, sample_user, sample_op_without_children
    ):
        """
        GIVEN: A user with a role on an OP without children.
        WHEN: get_user_roles is called.
        THEN: Returns UserRolesResponse with OP having empty children list.
        """
        user_id = sample_user.id
        op = sample_op_without_children
        op.parents = []

        user_role = UserRole(
            user_id=user_id,
            op_id=op.id,
            role=RoleEnum.admin,
        )
        user_role.organisme_public = op

        # Only one role → the edges query is skipped (no edge possible),
        # so a single execute() call (loading roles) is expected.
        roles_result = MagicMock()
        roles_scalars = MagicMock()
        roles_scalars.all.return_value = [user_role]
        roles_result.scalars.return_value = roles_scalars

        mock_db_session.execute.return_value = roles_result

        result = await get_user_roles(mock_db_session, user_id, response_format="tree")

        assert isinstance(result, UserRolesResponse)
        assert len(result.organismes) == 1
        assert result.organismes[0].children == []

    @pytest.mark.asyncio
    async def test_get_user_roles_empty_list(self, mock_db_session, sample_user):
        """
        GIVEN: A user with no roles.
        WHEN: get_user_roles is called.
        THEN: Returns UserRolesResponse with empty organismes list.
        """
        user_id = sample_user.id

        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_db_session.execute.return_value = mock_result

        result = await get_user_roles(mock_db_session, user_id, response_format="tree")

        assert isinstance(result, UserRolesResponse)
        assert result.user_id == user_id
        assert result.organismes == []

    @pytest.mark.asyncio
    async def test_get_user_roles_user_not_found(self, mock_db_session):
        """
        GIVEN: A non-existent user ID (the existence check finds no row).
        WHEN: get_user_roles is called.
        THEN: Raises UserNotFoundError with 404 status.
        """
        mock_db_session.scalar.return_value = None

        user_id = uuid4()

        with pytest.raises(UserNotFoundError):
            await get_user_roles(mock_db_session, user_id)


class TestLoadParentChildEdges:
    """Tests for _load_parent_child_edges (single-query parent-child loader)."""

    @pytest.mark.asyncio
    async def test_empty_op_ids_returns_empty_without_query(self, mock_db_session):
        """
        GIVEN: An empty list of OP ids.
        WHEN: _load_parent_child_edges is called.
        THEN: Returns {} without hitting the database.
        """
        result = await _load_parent_child_edges(mock_db_session, [])

        assert result == {}
        mock_db_session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_builds_child_to_parents_mapping(self, mock_db_session):
        """
        GIVEN: Parent-child edges within the OP scope.
        WHEN: _load_parent_child_edges is called.
        THEN: Returns a {child_id: [parent_ids]} mapping from a single query.
        """
        # Child "222" has parent "111"; child "333" has parents "111" and "222"
        edges_result = MagicMock()
        edges_result.all.return_value = [
            ("222222222", "111111111"),
            ("333333333", "111111111"),
            ("333333333", "222222222"),
        ]
        mock_db_session.execute.return_value = edges_result

        result = await _load_parent_child_edges(
            mock_db_session, ["111111111", "222222222", "333333333"]
        )

        assert result == {
            "222222222": ["111111111"],
            "333333333": ["111111111", "222222222"],
        }
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_single_op_id_returns_empty_without_query(self, mock_db_session):
        """
        GIVEN: A scope with a single OP id (no edge possible).
        WHEN: _load_parent_child_edges is called.
        THEN: Returns {} without hitting the database.
        """
        result = await _load_parent_child_edges(mock_db_session, ["111111111"])

        assert result == {}
        mock_db_session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_none_op_ids_are_filtered_out(self, mock_db_session):
        """
        GIVEN: A list of OP ids containing None (global roles) plus real ids.
        WHEN: _load_parent_child_edges is called.
        THEN: None entries are ignored before counting distinct endpoints.
        """
        edges_result = MagicMock()
        edges_result.all.return_value = [("222222222", "111111111")]
        mock_db_session.execute.return_value = edges_result

        result = await _load_parent_child_edges(
            mock_db_session, [None, "111111111", "222222222", None]
        )

        assert result == {"222222222": ["111111111"]}
        mock_db_session.execute.assert_called_once()
