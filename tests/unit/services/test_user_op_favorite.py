"""Unit tests for user-OP favorite service."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_op_favorite import UserOpFavorite
from app.services import user_op_favorite


@pytest.fixture
def mock_db():
    """Create a mock database session."""
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def sample_user_id():
    """Create a sample user ID."""
    return uuid4()


@pytest.fixture
def sample_op_id():
    """Create a sample organisation SIREN."""
    return "123456789"


@pytest.fixture
def sample_user(sample_user_id):
    """Create a sample user."""
    return User(
        id=sample_user_id,
        email="test@example.com",
        is_active=True,
    )


@pytest.fixture
def sample_op(sample_op_id):
    """Create a sample organisation."""
    return OrganismePublic(
        id=sample_op_id,
        nom="Test Commune",
        type_op=TypeOpEnum.commune,
    )


class TestAddUserFavoritesBatch:
    """Tests for add_user_favorites_batch service function."""

    @pytest.mark.asyncio
    async def test_add_user_favorites_batch_success(
        self, mock_db, sample_user_id, sample_user
    ):
        """Test successfully adding multiple favorites."""
        # op_ids are now SIREN strings
        op_ids = ["111111111", "222222222", "333333333", "444444444"]

        # Mock the organisation existence check (all orgs exist)
        org_check_result = MagicMock()
        org_check_result.all.return_value = [(op_id,) for op_id in op_ids]

        # Mock the existing favorites check (no existing favorites)
        existing_favs_result = MagicMock()
        existing_favs_result.all.return_value = []

        # Mock the insert operation
        insert_result = MagicMock()

        # Set up side_effect to return different mocks for each call
        mock_db.execute.side_effect = [
            org_check_result,  # First call: org existence check
            existing_favs_result,  # Second call: existing favorites check
            insert_result,  # Third call: insert operation
        ]

        # Execute
        result = await user_op_favorite.add_user_favorites_batch(
            db=mock_db,
            user_id=sample_user_id,
            op_ids=op_ids,
        )

        # Verify
        assert mock_db.execute.await_count == 3
        mock_db.commit.assert_awaited_once()
        assert result == 4


class TestGetUserFavorites:
    """Tests for get_user_favorites service function."""

    @pytest.mark.asyncio
    async def test_get_user_favorites_success(self, mock_db, sample_user_id):
        """Test getting list of favorites."""
        # Create sample OPs
        op1 = OrganismePublic(
            id="111111111",
            nom="Commune A",
            type_op=TypeOpEnum.commune,
        )
        op2 = OrganismePublic(
            id="222222222",
            nom="Commune B",
            type_op=TypeOpEnum.commune,
        )

        # Mock result
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = [op1, op2]
        result = MagicMock()
        result.scalars.return_value = scalars_mock
        mock_db.execute.return_value = result

        # Execute
        favorites = await user_op_favorite.get_user_favorites(
            db=mock_db,
            user_id=sample_user_id,
        )

        # Verify
        assert len(favorites) == 2
        assert favorites[0].nom == "Commune A"
        assert favorites[1].nom == "Commune B"

    @pytest.mark.asyncio
    async def test_get_user_favorites_empty(self, mock_db, sample_user_id):
        """Test getting empty list when no favorites."""
        # Mock empty result
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = []
        result = MagicMock()
        result.scalars.return_value = scalars_mock
        mock_db.execute.return_value = result

        # Execute
        favorites = await user_op_favorite.get_user_favorites(
            db=mock_db,
            user_id=sample_user_id,
        )

        # Verify
        assert len(favorites) == 0


class TestDeleteUserFavoritesBatch:
    """Tests for delete_user_favorites_batch service function."""

    @pytest.mark.asyncio
    async def test_delete_user_favorites_batch_success(self, mock_db, sample_user_id):
        """Test successfully deleting multiple favorites."""
        # op_ids are now SIREN strings
        op_ids = ["111111111", "222222222", "333333333"]

        # Mock favorites exist
        favorites = [
            UserOpFavorite(user_id=sample_user_id, op_id=op_id) for op_id in op_ids
        ]
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = favorites
        result = MagicMock()
        result.scalars.return_value = scalars_mock
        mock_db.execute.return_value = result

        # Execute
        deleted_count = await user_op_favorite.delete_user_favorites_batch(
            db=mock_db,
            user_id=sample_user_id,
            op_ids=op_ids,
        )

        # Verify
        assert deleted_count == 3
        assert mock_db.delete.await_count == 3
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delete_user_favorites_batch_some_not_exist(
        self, mock_db, sample_user_id
    ):
        """Test deleting batch when some favorites don't exist."""
        # op_ids are now SIREN strings
        op_ids = ["111111111", "222222222", "333333333"]

        # Mock only 2 favorites exist
        favorites = [
            UserOpFavorite(user_id=sample_user_id, op_id=op_ids[0]),
            UserOpFavorite(user_id=sample_user_id, op_id=op_ids[1]),
        ]
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = favorites
        result = MagicMock()
        result.scalars.return_value = scalars_mock
        mock_db.execute.return_value = result

        # Execute
        deleted_count = await user_op_favorite.delete_user_favorites_batch(
            db=mock_db,
            user_id=sample_user_id,
            op_ids=op_ids,
        )

        # Verify - should delete only 2
        assert deleted_count == 2
        assert mock_db.delete.await_count == 2
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delete_user_favorites_batch_none_exist(
        self, mock_db, sample_user_id
    ):
        """Test deleting batch when no favorites exist."""
        # op_ids are now SIREN strings
        op_ids = ["111111111", "222222222"]

        # Mock no favorites exist
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = []
        result = MagicMock()
        result.scalars.return_value = scalars_mock
        mock_db.execute.return_value = result

        # Execute
        deleted_count = await user_op_favorite.delete_user_favorites_batch(
            db=mock_db,
            user_id=sample_user_id,
            op_ids=op_ids,
        )

        # Verify
        assert deleted_count == 0
        mock_db.delete.assert_not_awaited()
        mock_db.commit.assert_awaited_once()


class TestDeleteFavoritesForUnauthorizedOps:
    """Tests for delete_favorites_for_unauthorized_ops."""

    @pytest.mark.asyncio
    async def test_no_favorites_returns_zero(self, mock_db, sample_user_id):
        """GIVEN a user with no favorites
        WHEN delete_favorites_for_unauthorized_ops is called
        THEN returns 0, no deletions
        """
        # Mock empty favorites
        fav_result = MagicMock()
        fav_result.all.return_value = []
        mock_db.execute.return_value = fav_result

        result = await user_op_favorite.delete_favorites_for_unauthorized_ops(
            db=mock_db,
            user_id=sample_user_id,
        )

        assert result == 0
        mock_db.delete.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_all_favorites_authorized_returns_zero(self, mock_db, sample_user_id):
        """GIVEN a user with favorites all matching their authorized OPs
        WHEN delete_favorites_for_unauthorized_ops is called
        THEN returns 0, no deletions
        """
        # First call: favorites
        fav_result = MagicMock()
        fav_result.all.return_value = [("111111111",), ("222222222",)]

        # Second call: authorized OPs (roles)
        role_result = MagicMock()
        role_result.all.return_value = [("111111111",), ("222222222",)]

        mock_db.execute.side_effect = [fav_result, role_result]

        result = await user_op_favorite.delete_favorites_for_unauthorized_ops(
            db=mock_db,
            user_id=sample_user_id,
        )

        assert result == 0
        mock_db.delete.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_some_favorites_unauthorized_deletes_them(
        self, mock_db, sample_user_id
    ):
        """GIVEN a user with favorites for OPs they no longer have roles for
        WHEN delete_favorites_for_unauthorized_ops is called
        THEN deletes only the unauthorized ones
        """
        # First call: favorites for ops 111, 222, 333
        fav_result = MagicMock()
        fav_result.all.return_value = [
            ("111111111",),
            ("222222222",),
            ("333333333",),
        ]

        # Second call: authorized OPs - only 111
        role_result = MagicMock()
        role_result.all.return_value = [("111111111",)]

        # Third call: delete_user_favorites_batch select
        fav1 = UserOpFavorite(user_id=sample_user_id, op_id="222222222")
        fav2 = UserOpFavorite(user_id=sample_user_id, op_id="333333333")
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = [fav1, fav2]
        delete_select_result = MagicMock()
        delete_select_result.scalars.return_value = scalars_mock

        mock_db.execute.side_effect = [
            fav_result,
            role_result,
            delete_select_result,
        ]

        result = await user_op_favorite.delete_favorites_for_unauthorized_ops(
            db=mock_db,
            user_id=sample_user_id,
        )

        assert result == 2
        assert mock_db.delete.await_count == 2
        mock_db.commit.assert_called()

    @pytest.mark.asyncio
    async def test_user_has_no_roles_all_favorites_deleted(
        self, mock_db, sample_user_id
    ):
        """GIVEN a user with favorites but no roles at all
        WHEN delete_favorites_for_unauthorized_ops is called
        THEN all favorites are deleted
        """
        # First call: favorites
        fav_result = MagicMock()
        fav_result.all.return_value = [("111111111",), ("222222222",)]

        # Second call: no authorized OPs
        role_result = MagicMock()
        role_result.all.return_value = []

        # Third call: delete
        fav1 = UserOpFavorite(user_id=sample_user_id, op_id="111111111")
        fav2 = UserOpFavorite(user_id=sample_user_id, op_id="222222222")
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = [fav1, fav2]
        delete_select_result = MagicMock()
        delete_select_result.scalars.return_value = scalars_mock

        mock_db.execute.side_effect = [
            fav_result,
            role_result,
            delete_select_result,
        ]

        result = await user_op_favorite.delete_favorites_for_unauthorized_ops(
            db=mock_db,
            user_id=sample_user_id,
        )

        assert result == 2
        assert mock_db.delete.await_count == 2


class TestDeleteFavoritesOnLostRoles:
    """Tests for delete_favorites_on_lost_roles (set-based, flush only)."""

    @pytest.mark.asyncio
    async def test_executes_delete_and_flushes_without_commit(
        self, mock_db, sample_user_id
    ):
        """GIVEN role rows deleted by a hierarchy change
        WHEN delete_favorites_on_lost_roles is called
        THEN one DELETE is executed, the session is flushed, nothing is committed
        and the number of deleted rows is returned."""
        result_mock = MagicMock()
        result_mock.rowcount = 2
        mock_db.execute.return_value = result_mock

        deleted = await user_op_favorite.delete_favorites_on_lost_roles(
            db=mock_db,
            lost_roles=[(sample_user_id, "111111111"), (sample_user_id, "222222222")],
        )

        assert deleted == 2
        mock_db.execute.assert_awaited_once()
        mock_db.flush.assert_awaited_once()
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_lost_role_skips_the_query(self, mock_db):
        """GIVEN no deleted role row
        WHEN delete_favorites_on_lost_roles is called
        THEN nothing is executed and zero is returned."""
        assert (
            await user_op_favorite.delete_favorites_on_lost_roles(
                db=mock_db, lost_roles=[]
            )
            == 0
        )
        mock_db.execute.assert_not_awaited()
