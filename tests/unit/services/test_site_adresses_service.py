"""Unit tests for get_site_adresses service function."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services.site import get_site_adresses


class TestGetSiteAdresses:
    """Tests for get_site_adresses function."""

    @pytest.mark.asyncio
    async def test_returns_adresses_for_site_with_buildings(self):
        """Site with buildings returns their addresses."""
        # GIVEN a mock db that returns 2 addresses
        mock_db = AsyncMock()
        mock_adresse_1 = MagicMock()
        mock_adresse_1.cle_interop_ban = "75056_1234_00001"
        mock_adresse_1.nom_voie = "Rue de Rivoli"
        mock_adresse_1.code_postal = "75001"

        mock_adresse_2 = MagicMock()
        mock_adresse_2.cle_interop_ban = "75056_5678_00002"
        mock_adresse_2.nom_voie = "Avenue des Champs-Elysees"
        mock_adresse_2.code_postal = "75008"

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [
            mock_adresse_1,
            mock_adresse_2,
        ]
        mock_db.execute = AsyncMock(return_value=mock_result)

        site_id = uuid4()

        # WHEN getting site addresses
        result = await get_site_adresses(mock_db, site_id)

        # THEN both addresses are returned
        assert len(result) == 2
        assert result[0].cle_interop_ban == "75056_1234_00001"
        assert result[0].nom_voie == "Rue de Rivoli"
        assert result[1].cle_interop_ban == "75056_5678_00002"
        assert result[1].code_postal == "75008"

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_no_buildings(self):
        """Site with no buildings returns empty list."""
        # GIVEN a mock db that returns no addresses
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute = AsyncMock(return_value=mock_result)

        site_id = uuid4()

        # WHEN getting site addresses
        result = await get_site_adresses(mock_db, site_id)

        # THEN an empty list is returned
        assert result == []

    @pytest.mark.asyncio
    async def test_calls_db_execute_once(self):
        """Function should execute a single DB query."""
        # GIVEN a mock db
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute = AsyncMock(return_value=mock_result)

        site_id = uuid4()

        # WHEN getting site addresses
        await get_site_adresses(mock_db, site_id)

        # THEN exactly one DB call is made
        mock_db.execute.assert_called_once()
