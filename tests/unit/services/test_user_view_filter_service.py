"""Unit tests for user_view_filter."""

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_view_filter import UserViewFilter
from app.schemas.user_view_filter import (
    UserViewFilterCreate,
    UserViewFilterUpdate,
)
from app.services import user_view_filter


@pytest.fixture
def mock_db():
    """Mock async database session."""
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()  # Synchronous method in SQLAlchemy
    db.delete = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.fixture
def sample_user_id() -> UUID:
    """Sample user UUID."""
    return uuid4()


@pytest.fixture
def sample_op_id() -> str:
    """Sample organisation SIREN (op_id is now a SIREN string)."""
    return "123456789"


@pytest.fixture
def sample_filter_id() -> UUID:
    """Sample filter UUID."""
    return uuid4()


@pytest.fixture
def sample_user(sample_user_id: UUID) -> User:
    """Sample user instance."""
    return User(
        id=sample_user_id,
        email="test@example.com",
    )


@pytest.fixture
def sample_op(sample_op_id: str) -> OrganismePublic:
    """Sample organisation instance.

    Note: id is now the SIREN (primary key). siren is a read-only alias.
    """
    return OrganismePublic(
        id=sample_op_id,  # id is now the SIREN
        nom="Test Organisation",
    )


@pytest.fixture
def sample_view_filter(
    sample_filter_id: UUID, sample_user_id: UUID, sample_op_id: str
) -> UserViewFilter:
    """Sample view filter instance."""
    return UserViewFilter(
        id=sample_filter_id,
        user_id=sample_user_id,
        op_id=sample_op_id,  # op_id is now a SIREN string
        name="My Filter",
        icon="filter-icon",
        filters={"filters": [], "sort": []},
    )


@pytest.fixture
def create_request(sample_op_id: str) -> UserViewFilterCreate:
    """Sample create request."""
    return UserViewFilterCreate(
        op_id=sample_op_id,
        name="New Filter",
        icon="new-icon",
        filters={"filters": [], "sort": []},
    )


@pytest.fixture
def update_request() -> UserViewFilterUpdate:
    """Sample update request."""
    return UserViewFilterUpdate(
        name="Updated Filter",
        icon="updated-icon",
    )


class TestCreateViewFilter:
    """Tests for create_view_filter function."""

    @pytest.mark.asyncio
    async def test_create_success(
        self,
        mock_db: AsyncMock,
        sample_user_id: UUID,
        sample_user: User,
        sample_op: OrganismePublic,
        create_request: UserViewFilterCreate,
    ):
        """Test successful filter creation."""
        # Configure mock for user exists check
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = sample_user

        # Configure mock for op exists check
        op_result = MagicMock()
        op_result.scalar_one_or_none.return_value = sample_op

        # Setup execute mock to return different results for each call
        mock_db.execute = AsyncMock(side_effect=[user_result, op_result])

        result = await user_view_filter.create_view_filter(
            db=mock_db,
            user_id=sample_user_id,
            data=create_request,
        )

        assert isinstance(result, UserViewFilter)
        assert result.name == create_request.name
        assert result.icon == create_request.icon
        assert result.filters == create_request.filters
        mock_db.add.assert_called_once()
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_create_user_not_found(
        self,
        mock_db: AsyncMock,
        sample_user_id: UUID,
        create_request: UserViewFilterCreate,
    ):
        """Test filter creation when user doesn't exist."""
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=user_result)

        with pytest.raises(HTTPException) as exc_info:
            await user_view_filter.create_view_filter(
                db=mock_db,
                user_id=sample_user_id,
                data=create_request,
            )

        assert exc_info.value.status_code == 404
        assert "User" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_create_duplicate_name(
        self,
        mock_db: AsyncMock,
        sample_user_id: UUID,
        sample_user: User,
        sample_op: OrganismePublic,
        create_request: UserViewFilterCreate,
    ):
        """Test filter creation with duplicate name."""
        user_result = MagicMock()
        user_result.scalar_one_or_none.return_value = sample_user

        op_result = MagicMock()
        op_result.scalar_one_or_none.return_value = sample_op

        mock_db.execute = AsyncMock(side_effect=[user_result, op_result])
        mock_db.commit = AsyncMock(side_effect=IntegrityError("", "", ""))

        with pytest.raises(HTTPException) as exc_info:
            await user_view_filter.create_view_filter(
                db=mock_db,
                user_id=sample_user_id,
                data=create_request,
            )

        assert exc_info.value.status_code == 409
        mock_db.rollback.assert_awaited_once()


class TestGetViewFilter:
    """Tests for get_view_filter function."""

    @pytest.mark.asyncio
    async def test_get_success(
        self,
        mock_db: AsyncMock,
        sample_filter_id: UUID,
        sample_user_id: UUID,
        sample_view_filter: UserViewFilter,
    ):
        """Test successful filter retrieval."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_view_filter
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await user_view_filter.get_view_filter(
            db=mock_db,
            filter_id=sample_filter_id,
            user_id=sample_user_id,
        )

        assert result == sample_view_filter

    @pytest.mark.asyncio
    async def test_get_not_found(
        self,
        mock_db: AsyncMock,
        sample_filter_id: UUID,
        sample_user_id: UUID,
    ):
        """Test filter retrieval when not found."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        with pytest.raises(HTTPException) as exc_info:
            await user_view_filter.get_view_filter(
                db=mock_db,
                filter_id=sample_filter_id,
                user_id=sample_user_id,
            )

        assert exc_info.value.status_code == 404


class TestListViewFilters:
    """Tests for list_view_filters function."""

    @pytest.mark.asyncio
    async def test_list_success(
        self,
        mock_db: AsyncMock,
        sample_user_id: UUID,
        sample_op_id: UUID,
        sample_view_filter: UserViewFilter,
    ):
        """Test successful filter listing."""
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [sample_view_filter]
        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await user_view_filter.list_view_filters(
            db=mock_db,
            user_id=sample_user_id,
            op_id=sample_op_id,
        )

        assert len(result) == 1
        assert result[0] == sample_view_filter

    @pytest.mark.asyncio
    async def test_list_empty(
        self,
        mock_db: AsyncMock,
        sample_user_id: UUID,
        sample_op_id: UUID,
    ):
        """Test filter listing with no results."""
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result = MagicMock()
        mock_result.scalars.return_value = mock_scalars
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await user_view_filter.list_view_filters(
            db=mock_db,
            user_id=sample_user_id,
            op_id=sample_op_id,
        )

        assert result == []


class TestUpdateViewFilter:
    """Tests for update_view_filter function."""

    @pytest.mark.asyncio
    async def test_update_success(
        self,
        mock_db: AsyncMock,
        sample_filter_id: UUID,
        sample_user_id: UUID,
        sample_view_filter: UserViewFilter,
        update_request: UserViewFilterUpdate,
    ):
        """Test successful filter update."""
        # Mock get_view_filter
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_view_filter
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await user_view_filter.update_view_filter(
            db=mock_db,
            filter_id=sample_filter_id,
            user_id=sample_user_id,
            data=update_request,
        )

        assert result.name == update_request.name
        assert result.icon == update_request.icon
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_update_name_conflict(
        self,
        mock_db: AsyncMock,
        sample_filter_id: UUID,
        sample_user_id: UUID,
        sample_view_filter: UserViewFilter,
        update_request: UserViewFilterUpdate,
    ):
        """Test filter update with name conflict."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_view_filter
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.commit = AsyncMock(side_effect=IntegrityError("", "", ""))

        with pytest.raises(HTTPException) as exc_info:
            await user_view_filter.update_view_filter(
                db=mock_db,
                filter_id=sample_filter_id,
                user_id=sample_user_id,
                data=update_request,
            )

        assert exc_info.value.status_code == 409
        mock_db.rollback.assert_awaited_once()


class TestDeleteViewFilter:
    """Tests for delete_view_filter function."""

    @pytest.mark.asyncio
    async def test_delete_success(
        self,
        mock_db: AsyncMock,
        sample_filter_id: UUID,
        sample_user_id: UUID,
        sample_view_filter: UserViewFilter,
    ):
        """Test successful filter deletion."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = sample_view_filter
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await user_view_filter.delete_view_filter(
            db=mock_db,
            filter_id=sample_filter_id,
            user_id=sample_user_id,
        )

        assert result is None
        mock_db.delete.assert_awaited_once()
        mock_db.commit.assert_awaited_once()
