"""
Unit tests for KPI service.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import kpi


@pytest.fixture
def mock_db():
    """Create a mock async database session."""
    return AsyncMock(spec=AsyncSession)


class TestGetSurfacePlancherTotale:
    @pytest.mark.asyncio
    async def test_returns_sum_of_surfaces(self, mock_db):
        """Test surface calculation with data."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 1500.5
        mock_db.execute.return_value = mock_result

        result = await kpi.get_surface_plancher_totale(mock_db, "123456789")

        assert result == 1500.5
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_data(self, mock_db):
        """Test surface calculation without data returns 0."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = None
        mock_db.execute.return_value = mock_result

        result = await kpi.get_surface_plancher_totale(mock_db, "123456789")

        assert result == 0.0
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_when_coalesce_returns_zero(self, mock_db):
        """Test surface calculation returns 0 when COALESCE returns 0."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 0.0
        mock_db.execute.return_value = mock_result

        result = await kpi.get_surface_plancher_totale(mock_db, "123456789")

        assert result == 0.0


class TestGetNombreSites:
    @pytest.mark.asyncio
    async def test_returns_site_count(self, mock_db):
        """Test site count."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 5
        mock_db.execute.return_value = mock_result

        result = await kpi.get_nombre_sites(mock_db, "123456789")

        assert result == 5
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_sites(self, mock_db):
        """Test site count returns 0 when no sites."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = None
        mock_db.execute.return_value = mock_result

        result = await kpi.get_nombre_sites(mock_db, "123456789")

        assert result == 0
        mock_db.execute.assert_called_once()


class TestGetNombrePDL:
    @pytest.mark.asyncio
    async def test_returns_pdl_count(self, mock_db):
        """Test PDL count."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 12
        mock_db.execute.return_value = mock_result

        result = await kpi.get_nombre_pdl(mock_db, "123456789")

        assert result == 12
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_pdl(self, mock_db):
        """Test PDL count returns 0 when no PDLs."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = None
        mock_db.execute.return_value = mock_result

        result = await kpi.get_nombre_pdl(mock_db, "123456789")

        assert result == 0
        mock_db.execute.assert_called_once()


class TestHasBatimentsSansSurface:
    @pytest.mark.asyncio
    async def test_returns_true_when_null_surfaces_exist(self, mock_db):
        """Test returns True when buildings have NULL surface."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 2  # 2 buildings without surface
        mock_db.execute.return_value = mock_result

        result = await kpi.has_batiments_sans_surface(mock_db, "123456789")

        assert result is True
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_false_when_all_surfaces_defined(self, mock_db):
        """Test returns False when all buildings have defined surface."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = 0
        mock_db.execute.return_value = mock_result

        result = await kpi.has_batiments_sans_surface(mock_db, "123456789")

        assert result is False
        mock_db.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_false_when_no_buildings(self, mock_db):
        """Test returns False when no buildings exist."""
        mock_result = MagicMock()
        mock_result.scalar.return_value = None
        mock_db.execute.return_value = mock_result

        result = await kpi.has_batiments_sans_surface(mock_db, "123456789")

        assert result is False
        mock_db.execute.assert_called_once()
