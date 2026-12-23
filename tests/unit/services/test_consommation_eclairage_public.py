"""Unit tests for public lighting consumption service."""

from unittest.mock import (
    AsyncMock,
    MagicMock,
    patch as mock_patch,
)

import pytest

from app.constants.audit import ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC
from app.schemas.consommation_eclairage_public import (
    ConsommationEclairagePublicCreate,
    ConsommationEclairagePublicUpdate,
)
from app.services.consommation_eclairage_public import (
    create_or_replace,
    delete_one,
    list_by_op,
    patch,
)


# Audit logging (and its op-name resolution) is exercised by dedicated audit
# tests; here we stub it out so these service tests stay focused on business logic.
_RESOLVE_OP = "app.services.consommation_eclairage_public.get_op_name_by_id"
_LOG_DELETE = "app.services.consommation_eclairage_public.log_delete_audit"
_EXTRACT_VALUES = "app.services.consommation_eclairage_public.extract_values"


@pytest.fixture
def mock_db_session():
    """Create a mock database session."""
    session = AsyncMock()
    session.execute = AsyncMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.fixture
def create_data():
    """Create sample creation data."""
    return ConsommationEclairagePublicCreate(
        op_id="219400801",
        annee=2024,
        nombre_points_lumineux=150,
        donnee_points_lumineux=250.5,
    )


@pytest.fixture
def update_data():
    """Create sample update data."""
    return ConsommationEclairagePublicUpdate(
        nombre_points_lumineux=160,
        donnee_points_lumineux=275.25,
    )


class TestCreateOrReplace:
    """Tests for create_or_replace service function."""

    @pytest.mark.asyncio
    @mock_patch(_RESOLVE_OP, new_callable=AsyncMock)
    async def test_create_or_replace_rounds_donnee_points(
        self, mock_resolve_op, mock_db_session, create_data
    ):
        """Test that donnee_points_lumineux is rounded to 2 decimals."""
        create_data.donnee_points_lumineux = 250.123456
        mock_resolve_op.return_value = "Mairie de Test"

        mock_db_session.execute.return_value = None
        mock_db_session.flush.return_value = None
        mock_db_session.commit.return_value = None

        added_objects = []

        def mock_add(obj):
            added_objects.append(obj)

        mock_db_session.add = mock_add
        mock_db_session.refresh = AsyncMock()

        await create_or_replace(mock_db_session, create_data.op_id, create_data)

        # Verify rounding
        assert added_objects[0].donnee_points_lumineux == 250.12


class TestPatch:
    """Tests for patch service function."""

    @pytest.mark.asyncio
    @mock_patch(_RESOLVE_OP, new_callable=AsyncMock)
    async def test_patch_rounds_donnee_points(self, mock_resolve_op, mock_db_session):
        """Test that patch rounds donnee_points_lumineux to 2 decimals."""
        mock_resolve_op.return_value = "Mairie de Test"
        update_data = ConsommationEclairagePublicUpdate(
            donnee_points_lumineux=250.123456
        )

        mock_consumption = MagicMock()
        mock_consumption.id = "test-id"
        mock_consumption.annee = 2024
        mock_consumption.op_id = "219400801"
        mock_consumption.nombre_points_lumineux = 150
        mock_consumption.donnee_points_lumineux = 250.5

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = mock_consumption
        mock_db_session.execute.return_value = mock_result
        mock_db_session.commit.return_value = None
        mock_db_session.refresh = AsyncMock()

        await patch(mock_db_session, "test-id", update_data)

        assert mock_consumption.donnee_points_lumineux == 250.12

    @pytest.mark.asyncio
    @mock_patch(_RESOLVE_OP, new_callable=AsyncMock)
    async def test_patch_preserves_unprovided_fields(
        self, mock_resolve_op, mock_db_session
    ):
        """Test that patch preserves fields that are not provided."""
        mock_resolve_op.return_value = "Mairie de Test"
        update_data = ConsommationEclairagePublicUpdate(nombre_points_lumineux=160)

        mock_consumption = MagicMock()
        mock_consumption.id = "test-id"
        mock_consumption.annee = 2024
        mock_consumption.op_id = "219400801"
        mock_consumption.nombre_points_lumineux = 150
        mock_consumption.donnee_points_lumineux = 250.5

        mock_result = MagicMock()
        mock_result.scalar_one.return_value = mock_consumption
        mock_db_session.execute.return_value = mock_result
        mock_db_session.commit.return_value = None
        mock_db_session.refresh = AsyncMock()

        await patch(mock_db_session, "test-id", update_data)

        # nombre_points_lumineux should be updated
        assert mock_consumption.nombre_points_lumineux == 160
        # donnee_points_lumineux should remain unchanged
        assert mock_consumption.donnee_points_lumineux == 250.5


class TestListByOp:
    """Tests for list_by_op service function."""

    @pytest.mark.asyncio
    async def test_list_by_op_returns_sorted_list(self, mock_db_session):
        """
        GIVEN two consumption rows returned by the database
        WHEN listing the consumptions of an OP without year filter
        THEN both rows come back in the order of the query (year descending)
        """
        mock_consumption1 = MagicMock()
        mock_consumption1.annee = 2024
        mock_consumption2 = MagicMock()
        mock_consumption2.annee = 2023

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [
            mock_consumption1,
            mock_consumption2,
        ]
        mock_db_session.execute.return_value = mock_result

        result = await list_by_op(mock_db_session, "219400801")

        assert len(result) == 2
        assert result[0].annee == 2024
        assert result[1].annee == 2023  # Sorted descending

    @pytest.mark.asyncio
    async def test_list_by_op_with_year_adds_the_year_criterion(self, mock_db_session):
        """
        GIVEN a year filter
        WHEN listing the consumptions of an OP
        THEN the executed statement restricts on both the OP and the year
        """
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db_session.execute.return_value = mock_result

        result = await list_by_op(mock_db_session, "219400801", 2024)

        assert result == []
        statement = str(mock_db_session.execute.call_args.args[0])
        assert "consommation_eclairage_public.op_id" in statement
        assert "consommation_eclairage_public.annee =" in statement


class TestDeleteOne:
    """Tests for delete_one service function."""

    @pytest.mark.asyncio
    @mock_patch(_EXTRACT_VALUES, return_value={"annee": 2024, "kwh": 1500.0})
    @mock_patch(_LOG_DELETE, new_callable=AsyncMock)
    @mock_patch(_RESOLVE_OP, new_callable=AsyncMock)
    async def test_delete_one_returns_true_and_audits_snapshot(
        self, mock_resolve_op, mock_log_delete, mock_extract, mock_db_session
    ):
        """GIVEN an existing consumption
        WHEN delete_one is called
        THEN True is returned and the DELETE audit carries the row snapshot
        captured before the DELETE (IS-1278)."""
        mock_resolve_op.return_value = "Mairie de Test"
        consumption = MagicMock()
        consumption.id = "test-id"
        consumption.annee = 2024
        consumption.op_id = "219400801"

        mock_result = MagicMock()
        mock_result.rowcount = 1
        mock_db_session.execute.return_value = mock_result
        mock_db_session.commit.return_value = None

        result = await delete_one(mock_db_session, consumption)

        assert result is True
        mock_extract.assert_called_once_with(consumption)
        mock_log_delete.assert_awaited_once_with(
            entity_type=ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
            entity_id="test-id",
            entity_name="pour l'année 2024",
            old_values={"annee": 2024, "kwh": 1500.0},
            op_id="219400801",
            op_name="Mairie de Test",
        )

    @pytest.mark.asyncio
    @mock_patch(_EXTRACT_VALUES, return_value={})
    @mock_patch(_LOG_DELETE, new_callable=AsyncMock)
    @mock_patch(_RESOLVE_OP, new_callable=AsyncMock)
    async def test_delete_one_returns_false_when_not_found(
        self, mock_resolve_op, mock_log_delete, _mock_extract, mock_db_session
    ):
        """GIVEN a consumption whose row no longer exists
        WHEN delete_one is called
        THEN False is returned and no DELETE audit is written."""
        mock_resolve_op.return_value = "Mairie de Test"
        consumption = MagicMock()
        consumption.id = "non-existent-id"
        consumption.annee = 2024
        consumption.op_id = "219400801"

        mock_result = MagicMock()
        mock_result.rowcount = 0
        mock_db_session.execute.return_value = mock_result
        mock_db_session.commit.return_value = None

        result = await delete_one(mock_db_session, consumption)

        assert result is False
        mock_log_delete.assert_not_awaited()
