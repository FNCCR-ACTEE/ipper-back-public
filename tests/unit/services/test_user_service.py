from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from faker import Faker
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_403_FORBIDDEN

from app.constants.user import USER_PREFERENCES_MAX_KEYS
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import RoleEnum
from app.exceptions.user import (
    UserNotFoundError,
    UserNotPendingError,
    UserPreferencesLimitError,
)
from app.models.organisme_public import OrganismePublic
from app.models.session import SessionUser
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.organisme_public import (
    OrganismePublicExternalVerificationResponse,
)
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.identity_provider.base import Identite
from app.services.permission import has_global_ipper_access, is_allowed
from app.services.session import invalidate_user_session, save_user_session
from app.services.user import (
    accept_cgu,
    activate_pending_user,
    build_roles_dict,
    create_user,
    delete_user_by_user_id,
    get_paginated_users_query,
    get_user_by_email,
    get_user_by_id,
    load_roles_with_organisme_details,
    resolve_api_entreprise_snapshot,
    update_user_info_if_needed,
    update_user_preferences,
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
        proconnect_siret=str(
            faker_instance.random_int(min=10000000000000, max=99999999999999)
        ),
        is_active=True,
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def sample_user_info(faker_instance):
    return Identite(
        sub=faker_instance.uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        siret=str(faker_instance.random_int(min=10000000000000, max=99999999999999)),
    )


@pytest.fixture
def sample_user_role(sample_user):
    return UserRole(
        user_id=sample_user.id,
        role=RoleEnum.admin,
        op_id="123456789",
    )


@pytest.fixture
def sample_organisme_public():
    """Sample OrganismePublic fixture."""
    from app.enums.type_op import TypeOpEnum

    return OrganismePublic(
        id="123456789",
        nom="Test Commune",
        type_op=TypeOpEnum.commune,
    )


@pytest.fixture
def sample_session_user(sample_user):
    return SessionUser(
        id=uuid4(),
        user_id=sample_user.id,
        app_token="test_jwt_token",
        is_active=True,
        issued_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
        user_agent="test_agent",
        ip="127.0.0.1",
    )


class TestGetUserByEmail:
    @pytest.mark.asyncio
    async def test_get_user_by_email_found(self, mock_db_session, sample_user):
        """Test successful user retrieval by email."""
        mock_scalars = MagicMock()
        mock_scalars.first.return_value = sample_user
        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_db_session.execute.return_value = mock_result

        result = await get_user_by_email(sample_user.email, mock_db_session)

        assert result == sample_user
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_user_by_email_not_found(self, mock_db_session, faker_instance):
        """Test user not found by email."""
        mock_scalars = MagicMock()
        mock_scalars.first.return_value = None
        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_db_session.execute.return_value = mock_result

        result = await get_user_by_email(faker_instance.email(), mock_db_session)

        assert result is None
        mock_db_session.execute.assert_called_once()


class TestGetUserById:
    @pytest.mark.asyncio
    async def test_get_user_by_id_found(self, mock_db_session, sample_user):
        """Test successful user retrieval by ID."""
        from unittest.mock import MagicMock

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_user
        mock_db_session.execute.return_value = mock_result

        result = await get_user_by_id(sample_user.id, mock_db_session)

        assert result == sample_user
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_user_by_id_not_found(self, mock_db_session):
        """Test user not found by ID raises error."""
        from unittest.mock import MagicMock

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        user_id = uuid4()

        with pytest.raises(UserNotFoundError) as exc_info:
            await get_user_by_id(user_id, mock_db_session)

        assert exc_info.value.status_code == HTTP_403_FORBIDDEN
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_user_by_id_custom_error_params(self, mock_db_session):
        """Test user not found with custom error parameters."""
        from unittest.mock import MagicMock

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        user_id = uuid4()
        custom_status = 404
        custom_message = "Custom error message"

        with pytest.raises(UserNotFoundError) as exc_info:
            await get_user_by_id(
                user_id,
                mock_db_session,
                error_status=custom_status,
                error_message=custom_message,
            )

        assert exc_info.value.status_code == custom_status
        assert exc_info.value.message == custom_message


class TestInvalidateUserSession:
    @pytest.mark.asyncio
    async def test_invalidate_user_session_success(self, mock_db_session, sample_user):
        """Test successful user session invalidation."""
        await invalidate_user_session(sample_user.id, mock_db_session)

        mock_db_session.execute.assert_called_once()
        mock_db_session.commit.assert_called_once()


class TestSaveUserSession:
    @pytest.mark.asyncio
    async def test_save_user_session_success(
        self, mock_db_session, sample_session_user
    ):
        """Test successful user session save."""
        with patch("app.services.session.async_insert_and_commit") as mock_insert:
            mock_insert.return_value = sample_session_user

            result = await save_user_session(sample_session_user, mock_db_session)

            assert result == sample_session_user
            # Should invalidate existing sessions first
            mock_db_session.execute.assert_called_once()
            mock_db_session.commit.assert_called_once()
            mock_insert.assert_called_once_with(mock_db_session, sample_session_user)


class TestCreateUser:
    @pytest.fixture(autouse=True)
    def _no_siren_resolution(self):
        """Keep these tests focused: the SIREN-resolution snapshot is
        exercised by its own test classes below."""
        with patch(
            "app.services.user.resolve_api_entreprise_snapshot",
            new_callable=AsyncMock,
            return_value=(None, None),
        ):
            yield

    @pytest.mark.asyncio
    async def test_create_user_success(self, mock_db_session, sample_user_info):
        """Test successful user creation."""
        expected_user = User(
            email=sample_user_info.email,
            is_active=False,
            proconnect_siret=sample_user_info.siret,
            prenom=sample_user_info.prenom,
            nom=sample_user_info.nom,
            is_pending=True,
        )

        with patch("app.services.user.async_insert_and_commit") as mock_insert:
            mock_insert.return_value = expected_user

            result = await create_user(sample_user_info, mock_db_session)

            assert result.email == sample_user_info.email
            assert result.prenom == sample_user_info.prenom
            assert result.nom == sample_user_info.nom
            assert result.proconnect_siret == sample_user_info.siret
            assert result.is_active is False  # New users are inactive by default
            assert result.is_pending is True  # New users are pending by default
            mock_insert.assert_called_once()


class TestLoadRolesWithOrganismeDetails:
    @pytest.mark.asyncio
    async def test_load_roles_with_organisme_details_success(
        self, mock_db_session, sample_user, sample_user_role, sample_organisme_public
    ):
        """Test successful role loading with organisme details.

        GIVEN a user with one role linked to an organisme public
        WHEN load_roles_with_organisme_details is called
        THEN a dict keyed by op_id is returned with role and op details
        """
        # Ensure the organisme ID matches the role's op_id for mapping to work
        sample_organisme_public.id = sample_user_role.op_id
        # selectinload populates the relationship on the ORM object
        sample_user_role.organisme_public = sample_organisme_public

        mock_roles_result = MagicMock()
        mock_roles_scalars = MagicMock()
        mock_roles_scalars.all.return_value = [sample_user_role]
        mock_roles_result.scalars.return_value = mock_roles_scalars

        mock_db_session.execute.return_value = mock_roles_result

        result = await load_roles_with_organisme_details(sample_user, mock_db_session)

        assert len(result) == 1
        assert sample_user_role.op_id in result
        role_detail = result[sample_user_role.op_id]
        assert isinstance(role_detail, UserRoleDetailResponse)
        assert role_detail.role == sample_user_role.role
        assert role_detail.op_detail is not None

        # Single query — selectinload handles the join
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_load_roles_with_organisme_details_no_roles(
        self, mock_db_session, sample_user
    ):
        """Test role loading when user has no roles."""
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_db_session.execute.return_value = mock_result

        result = await load_roles_with_organisme_details(sample_user, mock_db_session)

        assert result == {}
        # Should only call execute once for roles query
        mock_db_session.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_load_roles_with_organisme_details_missing_organisme(
        self, mock_db_session, sample_user, sample_user_role
    ):
        """Test role loading when organisme is missing.

        GIVEN a user role whose organisme_public relationship is None
        WHEN load_roles_with_organisme_details is called
        THEN op_detail is None in the response
        """
        # selectinload returns None when the OP doesn't exist
        sample_user_role.organisme_public = None

        mock_roles_result = MagicMock()
        mock_roles_scalars = MagicMock()
        mock_roles_scalars.all.return_value = [sample_user_role]
        mock_roles_result.scalars.return_value = mock_roles_scalars

        mock_db_session.execute.return_value = mock_roles_result

        result = await load_roles_with_organisme_details(sample_user, mock_db_session)

        assert len(result) == 1
        assert result[sample_user_role.op_id].op_detail is None


class TestBuildRolesDict:
    """Tests for build_roles_dict keying (opId vs 'global')."""

    def test_op_scoped_role_is_keyed_on_its_op(self, sample_user):
        """GIVEN an OP-scoped role
        WHEN build_roles_dict is called
        THEN it is keyed on the OP SIREN
        """
        role = UserRole(user_id=sample_user.id, op_id="123456789", role=RoleEnum.admin)

        result = build_roles_dict([role])

        assert "123456789" in result
        assert result["123456789"].role == RoleEnum.admin

    def test_global_role_without_op_is_keyed_global(self, sample_user):
        """GIVEN a real global role (op_id IS NULL)
        WHEN build_roles_dict is called
        THEN it is keyed 'global'
        """
        role = UserRole(user_id=sample_user.id, op_id=None, role=RoleEnum.ipper_admin)

        result = build_roles_dict([role])

        assert result["global"].role == RoleEnum.ipper_admin

    def test_global_role_stored_on_op_row_is_not_keyed_global(self, sample_user):
        """GIVEN an incoherent row: global role stored on an OP (legacy escalation)
        WHEN build_roles_dict is called
        THEN it stays scoped to that OP and grants no global access
        """
        role = UserRole(
            user_id=sample_user.id, op_id="400000001", role=RoleEnum.ipper_admin
        )

        result = build_roles_dict([role])

        assert "global" not in result
        assert result["400000001"].role == RoleEnum.ipper_admin

        user = UserResponse(
            id=sample_user.id,
            email=sample_user.email,
            roles=result,
        )
        assert has_global_ipper_access(user) is False
        # No permission in the global context (op_id=None)
        assert (
            is_allowed(user, None, PermissionEnum.write, ModuleEnum.gestion_equipe)
            is False
        )

    def test_op_role_without_op_is_ignored(self, sample_user):
        """GIVEN an incoherent row: OP role without op_id
        WHEN build_roles_dict is called
        THEN it is dropped (never keyed None nor 'global')
        """
        role = UserRole(user_id=sample_user.id, op_id=None, role=RoleEnum.admin)

        result = build_roles_dict([role])

        assert result == {}

        user = UserResponse(
            id=sample_user.id,
            email=sample_user.email,
            roles=result,
        )
        # A NULL key would match the global context (op_id=None)
        assert (
            is_allowed(user, None, PermissionEnum.write, ModuleEnum.gestion_equipe)
            is False
        )


class TestGetPaginatedUsersQuery:
    @pytest.mark.asyncio
    async def test_get_paginated_users_query_desc_order(
        self, mock_db_session, sample_user
    ):
        """Test paginated query with descending order."""
        mock_count_result = MagicMock()
        mock_count_scalars = MagicMock()
        mock_count_scalars.all.return_value = [sample_user.id]
        mock_count_result.scalars.return_value = mock_count_scalars

        mock_users_result = MagicMock()
        mock_unique = MagicMock()
        mock_users_scalars = MagicMock()
        mock_users_scalars.all.return_value = [sample_user]
        mock_unique.scalars.return_value = mock_users_scalars
        mock_users_result.unique.return_value = mock_unique

        mock_db_session.execute.side_effect = [mock_count_result, mock_users_result]

        with patch(
            "app.services.user.load_roles_with_organisme_details"
        ) as mock_load_roles:
            mock_load_roles.return_value = {}

            await get_paginated_users_query(
                mock_db_session,
                activated=None,
                page=2,
                page_size=5,
                order_direction="DESC",
            )

            # Verify calls
            assert mock_db_session.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_get_paginated_users_query_empty_results(self, mock_db_session):
        """Test paginated query with no results."""
        # Mock count query - return 0
        mock_count_result = MagicMock()
        mock_count_result.scalar_one.return_value = 0

        # Mock users query - empty
        mock_users_result = MagicMock()
        mock_unique = MagicMock()
        mock_users_scalars = MagicMock()
        mock_users_scalars.all.return_value = []
        mock_unique.scalars.return_value = mock_users_scalars
        mock_users_result.unique.return_value = mock_unique

        mock_db_session.execute.side_effect = [mock_count_result, mock_users_result]

        result = await get_paginated_users_query(
            mock_db_session,
            activated=False,
            page=1,
            page_size=10,
            order_direction="asc",
        )

        assert result.total == 0
        assert len(result.items) == 0
        assert result.total_pages == 0

    @pytest.mark.asyncio
    async def test_get_paginated_users_with_last_login_at(self, mock_db_session):
        """
        GIVEN: Un utilisateur avec une session créée
        WHEN: On récupère la liste paginée des utilisateurs
        THEN: last_login_at doit être présent dans la réponse
        """
        # Mock count query
        mock_count_result = MagicMock()
        mock_count_result.scalar_one.return_value = 1

        # Mock user with session data
        user_with_session = MagicMock()
        user_with_session.id = uuid4()
        user_with_session.email = "test@example.com"
        user_with_session.nom = "Test"
        user_with_session.prenom = "User"
        user_with_session.proconnect_siret = "12345678900011"
        user_with_session.is_active = True
        user_with_session.is_pending = False
        user_with_session.created_at = datetime(2025, 1, 1, tzinfo=UTC)
        user_with_session.updated_at = None
        user_with_session.roles = []

        # Simulate last_login_at from subquery
        last_login_at = datetime(2025, 2, 15, 14, 30, tzinfo=UTC)

        # Mock the result as (user, last_login_at) tuple
        mock_users_result = MagicMock()
        mock_users_result.all.return_value = [(user_with_session, last_login_at)]

        mock_db_session.execute.side_effect = [mock_count_result, mock_users_result]

        result = await get_paginated_users_query(
            mock_db_session,
            activated=None,
            page=1,
            page_size=10,
            order_direction="desc",
        )

        # THEN: Vérifier que last_login_at est présent
        assert len(result.items) == 1
        assert result.items[0].last_login_at == last_login_at

    @pytest.mark.asyncio
    async def test_get_paginated_users_without_session(self, mock_db_session):
        """
        GIVEN: Un utilisateur sans session (jamais connecté)
        WHEN: On récupère la liste paginée
        THEN: last_login_at doit être None
        """
        # Mock count query
        mock_count_result = MagicMock()
        mock_count_result.scalar_one.return_value = 1

        # Mock user without session
        user_without_session = MagicMock()
        user_without_session.id = uuid4()
        user_without_session.email = "new@example.com"
        user_without_session.nom = "New"
        user_without_session.prenom = "User"
        user_without_session.proconnect_siret = "98765432100011"
        user_without_session.is_active = False
        user_without_session.is_pending = True
        user_without_session.created_at = datetime(2025, 2, 16, tzinfo=UTC)
        user_without_session.updated_at = None
        user_without_session.roles = []

        # No session: last_login_at is None
        mock_users_result = MagicMock()
        mock_users_result.all.return_value = [(user_without_session, None)]

        mock_db_session.execute.side_effect = [mock_count_result, mock_users_result]

        result = await get_paginated_users_query(
            mock_db_session,
            activated=None,
            page=1,
            page_size=10,
            order_direction="desc",
        )

        # THEN: last_login_at doit être None
        assert len(result.items) == 1
        assert result.items[0].last_login_at is None


class TestDeleteUserByUserId:
    @pytest.mark.asyncio
    async def test_delete_user_by_user_id_success(self, mock_db_session, sample_user):
        """Test successful user deletion."""
        with patch("app.services.user.get_user_by_id") as mock_get_user:
            mock_get_user.return_value = sample_user

            await delete_user_by_user_id(sample_user.id, mock_db_session)

            mock_get_user.assert_called_once_with(
                user_id=sample_user.id, db=mock_db_session
            )
            mock_db_session.delete.assert_called_once_with(sample_user)
            mock_db_session.commit.assert_called_once()


class TestUpdateUserInfoIfNeeded:
    @pytest.fixture(autouse=True)
    def _no_siren_resolution(self):
        """Keep these tests focused: the SIREN-resolution snapshot is
        exercised by its own test classes below."""
        with patch(
            "app.services.user.resolve_api_entreprise_snapshot",
            new_callable=AsyncMock,
            return_value=(None, None),
        ):
            yield

    @pytest.mark.asyncio
    async def test_update_user_info_if_needed_all_fields_changed(
        self, mock_db_session, sample_user, faker_instance
    ):
        """Test updating user info when all fields have changed."""
        new_user_info = Identite(
            sub="provider-sub",
            email=sample_user.email,  # Keep email same
            prenom="New First Name",
            nom="New Last Name",
            siret="999999999999999",  # Different SIRET
        )

        # Set initial values different from new_user_info
        sample_user.prenom = "Old First Name"
        sample_user.nom = "Old Last Name"
        sample_user.proconnect_siret = "111111111111111"

        result = await update_user_info_if_needed(
            sample_user, new_user_info, mock_db_session
        )

        assert result == sample_user
        assert sample_user.prenom == new_user_info.prenom
        assert sample_user.nom == new_user_info.nom
        assert sample_user.proconnect_siret == new_user_info.siret

        # Should commit and refresh since fields changed
        mock_db_session.commit.assert_called_once()
        mock_db_session.refresh.assert_called_once_with(sample_user)

    @pytest.mark.asyncio
    async def test_update_user_info_if_needed_no_changes(
        self, mock_db_session, sample_user
    ):
        """Test updating user info when no fields have changed."""
        user_info = Identite(
            sub="provider-sub",
            email=sample_user.email,
            prenom=sample_user.prenom,
            nom=sample_user.nom,
            siret=sample_user.proconnect_siret,
        )

        result = await update_user_info_if_needed(
            sample_user, user_info, mock_db_session
        )

        assert result == sample_user
        # Should not commit or refresh if no changes
        mock_db_session.commit.assert_not_called()
        mock_db_session.refresh.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_user_info_if_needed_partial_changes(
        self, mock_db_session, sample_user
    ):
        """Test updating user info with only some fields changed."""
        new_user_info = Identite(
            sub="provider-sub",
            email=sample_user.email,
            prenom="New First Name",  # Only this changes
            nom=sample_user.nom,
            siret=sample_user.proconnect_siret,
        )

        # Set different initial first name
        sample_user.prenom = "Old First Name"

        result = await update_user_info_if_needed(
            sample_user, new_user_info, mock_db_session
        )

        assert result == sample_user
        assert sample_user.prenom == new_user_info.prenom

        # Should commit and refresh since one field changed
        mock_db_session.commit.assert_called_once()
        mock_db_session.refresh.assert_called_once_with(sample_user)


class TestAcceptCgu:
    def test_accept_cgu_stamps_timestamp(self, sample_user):
        """
        GIVEN a user with no CGU acceptance recorded
        WHEN accept_cgu is called
        THEN cgu_accepted_at is set to a recent UTC timestamp
        """
        sample_user.cgu_accepted_at = None
        before = datetime.now(UTC)

        accept_cgu(sample_user)

        after = datetime.now(UTC)
        assert sample_user.cgu_accepted_at is not None
        assert before <= sample_user.cgu_accepted_at <= after
        assert sample_user.cgu_accepted_at.tzinfo is not None


class TestUpdateUserPreferences:
    @pytest.mark.asyncio
    async def test_merges_given_keys_and_keeps_the_others(
        self, mock_db_session, sample_user
    ):
        """
        GIVEN a user holding two preferences
        WHEN one is overwritten and a new one is added
        THEN the untouched key is kept, the bag is written and committed
        """
        sample_user.preferences = {"tutoBienvenueVu": True, "encartDataHidden": True}
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_user
        mock_db_session.execute.return_value = mock_result

        merged = await update_user_preferences(
            user_id=sample_user.id,
            preferences={"tutoBienvenueVu": False, "tutoRnbVu": True},
            db=mock_db_session,
        )

        assert merged == {
            "tutoBienvenueVu": False,
            "encartDataHidden": True,
            "tutoRnbVu": True,
        }
        assert sample_user.preferences == merged
        mock_db_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_refuses_a_merge_exceeding_the_limit_without_writing(
        self, mock_db_session, sample_user
    ):
        """
        GIVEN a user already holding the maximum number of preferences
        WHEN a patch adds one more key
        THEN UserPreferencesLimitError is raised and nothing is written
        """
        before = {f"k{i}": True for i in range(USER_PREFERENCES_MAX_KEYS)}
        sample_user.preferences = dict(before)
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_user
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(UserPreferencesLimitError):
            await update_user_preferences(
                user_id=sample_user.id,
                preferences={"oneMore": True},
                db=mock_db_session,
            )

        assert sample_user.preferences == before
        mock_db_session.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_locks_the_row_for_the_merge(self, mock_db_session, sample_user):
        """
        GIVEN a user row
        WHEN its preferences are patched
        THEN the row is selected FOR UPDATE so concurrent patches serialize
        """
        sample_user.preferences = {}
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_user
        mock_db_session.execute.return_value = mock_result

        await update_user_preferences(
            user_id=sample_user.id, preferences={"a": True}, db=mock_db_session
        )

        statement = mock_db_session.execute.call_args.args[0]
        assert "FOR UPDATE" in str(statement.compile(dialect=postgresql.dialect()))

    @pytest.mark.asyncio
    async def test_unknown_user_is_refused(self, mock_db_session):
        """
        GIVEN no user row for the id
        WHEN its preferences are patched
        THEN UserNotFoundError is raised and nothing is committed
        """
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db_session.execute.return_value = mock_result

        with pytest.raises(UserNotFoundError):
            await update_user_preferences(
                user_id=uuid4(), preferences={"a": True}, db=mock_db_session
            )

        mock_db_session.commit.assert_not_awaited()


class TestGetUserOrganisation:
    """Unit tests for the user fiche organisation endpoint (IS-1491)."""

    def _make_user(self, faker_instance, **kwargs) -> User:
        defaults = {
            "id": uuid4(),
            "email": faker_instance.email(),
            "is_active": True,
            "is_pending": False,
        }
        defaults.update(kwargs)
        return User(**defaults)

    @pytest.mark.asyncio
    @patch("app.services.user.get_op_by_siren", new_callable=AsyncMock)
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_public_org_resolved_from_op(
        self, mock_get_user, mock_get_op, mock_db_session, faker_instance
    ):
        """GIVEN a user whose SIREN matches an organisme_public
        WHEN resolving the organisation
        THEN nom/type come from the OP, siret from ProConnect
        """
        from app.enums.type_op import TypeOpEnum
        from app.services.user import get_user_organisation

        user = self._make_user(faker_instance, proconnect_siret="21940080100017")
        mock_get_user.return_value = user
        mock_get_op.return_value = OrganismePublic(
            id="219400801", nom="Vincennes", type_op=TypeOpEnum.commune
        )

        result = await get_user_organisation(mock_db_session, user.id)

        assert result.nom == "Vincennes"
        assert result.siren == "219400801"
        assert result.siret == "21940080100017"
        assert result.type == "commune"
        mock_get_op.assert_awaited_once_with(mock_db_session, "219400801")

    @pytest.mark.asyncio
    @patch("app.services.user.get_op_by_siren", new_callable=AsyncMock)
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_private_org_uses_api_entreprise_snapshot(
        self, mock_get_user, mock_get_op, mock_db_session, faker_instance
    ):
        """GIVEN a private-org user with the SIREN-resolution snapshot populated
        WHEN resolving the organisation
        THEN nom comes from the snapshot and type is derived from the statut
        """
        from app.services.user import get_user_organisation

        user = self._make_user(
            faker_instance,
            proconnect_siret="99988877700011",
            api_entreprise_nom="BTP CONSULTANTS",
            api_entreprise_statut="private_entity",
        )
        mock_get_user.return_value = user
        mock_get_op.return_value = None  # SIREN not a known OP

        result = await get_user_organisation(mock_db_session, user.id)

        assert result.nom == "BTP CONSULTANTS"
        assert result.type == "private"
        assert result.siren == "999888777"
        assert result.siret == "99988877700011"

    @pytest.mark.asyncio
    @patch("app.services.user.get_op_by_siren", new_callable=AsyncMock)
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_private_org_without_snapshot_returns_nulls(
        self, mock_get_user, mock_get_op, mock_db_session, faker_instance
    ):
        """GIVEN a private-org user whose SIREN snapshot was never resolved
        WHEN resolving the organisation
        THEN nom/type are null
        """
        from app.services.user import get_user_organisation

        user = self._make_user(
            faker_instance,
            proconnect_siret="99988877700011",
            api_entreprise_nom=None,
            api_entreprise_statut=None,
        )
        mock_get_user.return_value = user
        mock_get_op.return_value = None

        result = await get_user_organisation(mock_db_session, user.id)

        assert result.nom is None
        assert result.type is None
        assert result.siren == "999888777"
        assert result.siret == "99988877700011"

    @pytest.mark.asyncio
    @patch("app.services.user.get_op_by_siren", new_callable=AsyncMock)
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_user_without_siret_skips_op_lookup(
        self, mock_get_user, mock_get_op, mock_db_session, faker_instance
    ):
        """GIVEN a user without proconnect_siret
        WHEN resolving the organisation
        THEN no OP lookup happens and everything is null
        """
        from app.services.user import get_user_organisation

        user = self._make_user(faker_instance, proconnect_siret=None)
        mock_get_user.return_value = user

        result = await get_user_organisation(mock_db_session, user.id)

        mock_get_op.assert_not_awaited()
        assert result.nom is None
        assert result.siret is None
        assert result.siren is None
        assert result.type is None

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_unknown_user_raises(self, mock_get_user, mock_db_session):
        """GIVEN an unknown user id
        WHEN resolving the organisation
        THEN the not-found error propagates
        """
        from app.services.user import get_user_organisation

        mock_get_user.side_effect = UserNotFoundError(
            message="not found", status_code=HTTP_403_FORBIDDEN
        )

        with pytest.raises(UserNotFoundError):
            await get_user_organisation(mock_db_session, uuid4())


def _resolution(status, op_name, type_, source):
    """Build a resolution response as resolve_siren_entity_type returns it."""
    return OrganismePublicExternalVerificationResponse(
        status=status,
        op_name=op_name,
        type=type_,
        source=source,
        siren="999888777",
    )


class TestResolveApiEntrepriseSnapshot:
    """Best-effort (nom, statut) snapshot taken from the SIREN resolution."""

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_siren_entity_type", new_callable=AsyncMock)
    async def test_known_op_keeps_nom_null(self, mock_resolve, mock_db_session):
        """GIVEN a SIREN known to the IPPER referentiel
        WHEN taking the snapshot
        THEN the statut is stored but the nom stays None: organisme_public.nom
        is authoritative, the column only holds external-API names
        """
        mock_resolve.return_value = _resolution(
            "known_op", "Ile-de-France", "public", "database"
        )

        nom, statut = await resolve_api_entreprise_snapshot(
            mock_db_session, "99988877700011"
        )

        assert (nom, statut) == (None, "known_op")
        mock_resolve.assert_awaited_once_with(mock_db_session, "999888777")

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_siren_entity_type", new_callable=AsyncMock)
    async def test_private_entity_stores_external_name(
        self, mock_resolve, mock_db_session
    ):
        """GIVEN a SIREN resolved as a private entity by the external API
        WHEN taking the snapshot
        THEN both the API name and the statut are kept
        """
        mock_resolve.return_value = _resolution(
            "private_entity", "SASU FNCCR", "private", "external_api"
        )

        nom, statut = await resolve_api_entreprise_snapshot(
            mock_db_session, "99988877700011"
        )

        assert (nom, statut) == ("SASU FNCCR", "private_entity")

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_siren_entity_type", new_callable=AsyncMock)
    async def test_not_found_stores_statut_only(self, mock_resolve, mock_db_session):
        """GIVEN a SIREN unknown to both the referentiel and the external API
        WHEN taking the snapshot
        THEN the statut is kept and the empty API name collapses to None
        """
        mock_resolve.return_value = _resolution("not_found", "", None, "external_api")

        nom, statut = await resolve_api_entreprise_snapshot(
            mock_db_session, "99988877700011"
        )

        assert (nom, statut) == (None, "not_found")

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_siren_entity_type", new_callable=AsyncMock)
    async def test_resolution_failure_yields_empty_snapshot(
        self, mock_resolve, mock_db_session
    ):
        """GIVEN the external API failing (network, timeout, 429)
        WHEN taking the snapshot
        THEN it degrades to (None, None) instead of raising — a login must
        never fail on the snapshot, and NULL re-triggers the backfill later
        """
        mock_resolve.side_effect = Exception("API down")

        nom, statut = await resolve_api_entreprise_snapshot(
            mock_db_session, "99988877700011"
        )

        assert (nom, statut) == (None, None)

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_siren_entity_type", new_callable=AsyncMock)
    async def test_missing_siret_skips_resolution(self, mock_resolve, mock_db_session):
        """GIVEN a user without a usable SIRET
        WHEN taking the snapshot
        THEN nothing is resolved at all
        """
        assert await resolve_api_entreprise_snapshot(mock_db_session, None) == (
            None,
            None,
        )
        assert await resolve_api_entreprise_snapshot(mock_db_session, "12345678") == (
            None,
            None,
        )
        mock_resolve.assert_not_awaited()


class TestCreateUserSnapshot:
    """create_user persists the SIREN-resolution snapshot."""

    @pytest.mark.asyncio
    @patch("app.services.user.async_insert_and_commit")
    @patch("app.services.user.resolve_api_entreprise_snapshot", new_callable=AsyncMock)
    async def test_create_user_persists_snapshot(
        self, mock_snapshot, mock_insert, mock_db_session, sample_user_info
    ):
        """GIVEN a first ProConnect login of a private-entity user
        WHEN the user is created
        THEN the snapshot lands on the new row
        """
        mock_snapshot.return_value = ("SASU FNCCR", "private_entity")
        mock_insert.side_effect = lambda _db, user: user

        result = await create_user(sample_user_info, mock_db_session)

        assert result.api_entreprise_nom == "SASU FNCCR"
        assert result.api_entreprise_statut == "private_entity"
        mock_snapshot.assert_awaited_once_with(mock_db_session, sample_user_info.siret)


class TestApiEntrepriseBackfill:
    """update_user_info_if_needed backfills the snapshot exactly once."""

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_api_entreprise_snapshot", new_callable=AsyncMock)
    async def test_null_statut_is_backfilled(
        self, mock_snapshot, mock_db_session, sample_user, sample_user_info
    ):
        """GIVEN an existing user whose snapshot was never taken (statut NULL)
        WHEN they log in again
        THEN the snapshot is resolved once and persisted
        """
        sample_user.prenom = sample_user_info.prenom
        sample_user.nom = sample_user_info.nom
        sample_user.proconnect_siret = sample_user_info.siret
        sample_user.api_entreprise_statut = None
        mock_snapshot.return_value = ("SASU FNCCR", "private_entity")

        await update_user_info_if_needed(sample_user, sample_user_info, mock_db_session)

        assert sample_user.api_entreprise_nom == "SASU FNCCR"
        assert sample_user.api_entreprise_statut == "private_entity"
        mock_db_session.commit.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_api_entreprise_snapshot", new_callable=AsyncMock)
    async def test_existing_statut_is_never_re_resolved(
        self, mock_snapshot, mock_db_session, sample_user, sample_user_info
    ):
        """GIVEN a user whose snapshot is already set
        WHEN they log in again
        THEN no resolution happens and the stored value is untouched
        """
        sample_user.prenom = sample_user_info.prenom
        sample_user.nom = sample_user_info.nom
        sample_user.proconnect_siret = sample_user_info.siret
        sample_user.api_entreprise_nom = None
        sample_user.api_entreprise_statut = "known_op"

        await update_user_info_if_needed(sample_user, sample_user_info, mock_db_session)

        assert sample_user.api_entreprise_statut == "known_op"
        mock_snapshot.assert_not_awaited()
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user.resolve_api_entreprise_snapshot", new_callable=AsyncMock)
    async def test_failed_resolution_leaves_null_for_retry(
        self, mock_snapshot, mock_db_session, sample_user, sample_user_info
    ):
        """GIVEN the resolution failing during the backfill
        WHEN the user logs in
        THEN nothing is written: statut stays NULL so the next login retries
        """
        sample_user.prenom = sample_user_info.prenom
        sample_user.nom = sample_user_info.nom
        sample_user.proconnect_siret = sample_user_info.siret
        sample_user.api_entreprise_statut = None
        mock_snapshot.return_value = (None, None)

        await update_user_info_if_needed(sample_user, sample_user_info, mock_db_session)

        assert sample_user.api_entreprise_statut is None
        mock_db_session.commit.assert_not_called()


class TestActivatePendingUser:
    """Unit tests for the superadmin pending-user activation."""

    def _make_user(self, faker_instance, **kwargs) -> User:
        defaults = {
            "id": uuid4(),
            "email": faker_instance.email(),
            "is_active": False,
            "is_pending": True,
            "roles": [],
        }
        defaults.update(kwargs)
        return User(**defaults)

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_pending_user_is_activated(
        self, mock_get_user, mock_db_session, faker_instance
    ):
        """GIVEN a user awaiting validation (is_active=False, is_pending=True)
        WHEN activating the user
        THEN active becomes True, pending becomes False and the change is committed
        """
        user = self._make_user(faker_instance)
        mock_get_user.return_value = user

        result = await activate_pending_user(user_id=user.id, db=mock_db_session)

        assert result.is_active is True
        assert result.is_pending is False
        mock_db_session.commit.assert_awaited_once()
        mock_db_session.refresh.assert_awaited_once_with(user)

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_already_active_user_is_rejected(
        self, mock_get_user, mock_db_session, faker_instance
    ):
        """GIVEN a user already active (is_active=True, is_pending=False)
        WHEN activating the user
        THEN UserNotPendingError is raised and nothing is written
        """
        user = self._make_user(faker_instance, is_active=True, is_pending=False)
        mock_get_user.return_value = user

        with pytest.raises(UserNotPendingError):
            await activate_pending_user(user_id=user.id, db=mock_db_session)

        assert user.is_active is True
        assert user.is_pending is False
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_deactivated_user_is_rejected(
        self, mock_get_user, mock_db_session, faker_instance
    ):
        """GIVEN a deactivated user (is_active=False, is_pending=False)
        WHEN activating the user
        THEN UserNotPendingError is raised and the user stays deactivated
        """
        user = self._make_user(faker_instance, is_active=False, is_pending=False)
        mock_get_user.return_value = user

        with pytest.raises(UserNotPendingError):
            await activate_pending_user(user_id=user.id, db=mock_db_session)

        assert user.is_active is False
        assert user.is_pending is False
        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_unknown_user_propagates_not_found(
        self, mock_get_user, mock_db_session
    ):
        """GIVEN no user matching the given id
        WHEN activating the user
        THEN the 404 UserNotFoundError from get_user_by_id propagates
        """
        mock_get_user.side_effect = UserNotFoundError(
            message="Membre non trouvé", status_code=404
        )

        with pytest.raises(UserNotFoundError):
            await activate_pending_user(user_id=uuid4(), db=mock_db_session)

        mock_db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.services.user.get_user_by_id", new_callable=AsyncMock)
    async def test_roles_are_left_untouched(
        self, mock_get_user, mock_db_session, faker_instance
    ):
        """GIVEN a pending user holding a preselected role
        WHEN activating the user
        THEN the role list is exactly the same object, unmodified
        """
        role = UserRole(role=RoleEnum.editor, op_id="123456789")
        user = self._make_user(faker_instance, roles=[role])
        mock_get_user.return_value = user

        await activate_pending_user(user_id=user.id, db=mock_db_session)

        assert user.roles == [role]
        assert user.roles[0].role == RoleEnum.editor


class TestUpdateUserInfoWithoutSiret:
    """A provider without SIRET claim never erases the known SIRET."""

    @pytest.mark.asyncio
    @patch(
        "app.services.user.resolve_api_entreprise_snapshot",
        new_callable=AsyncMock,
        return_value=(None, None),
    )
    async def test_known_siret_is_kept(
        self, mock_snapshot, mock_db_session, sample_user
    ):
        """GIVEN an account with a SIRET and an identity without SIRET
        WHEN update_user_info_if_needed is called
        THEN the SIRET of the account is unchanged
        """
        sample_user.proconnect_siret = "21940080000013"
        identite = Identite(
            sub="provider-sub",
            email=sample_user.email,
            prenom=sample_user.prenom,
            nom=sample_user.nom,
            siret=None,
        )

        await update_user_info_if_needed(sample_user, identite, mock_db_session)

        assert sample_user.proconnect_siret == "21940080000013"
        mock_db_session.commit.assert_not_called()
