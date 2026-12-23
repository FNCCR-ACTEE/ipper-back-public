"""Unit tests for the adresse service (get_or_create_adresse)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.adresse import AdresseNotFoundError
from app.exceptions.referentiel import ReferentielUnavailableError
from app.models import Adresse
from app.schemas.adresse import AdresseCreate
from app.schemas.geojson import Point as GeoJSONPoint
from app.services import adresse as adresse_service


@pytest.fixture
def mock_db() -> AsyncMock:
    """Return a mock AsyncSession."""
    return AsyncMock(spec=AsyncSession)


def _make_adresse(cle_interop_ban: str, **kwargs) -> Adresse:
    """Helper to create an Adresse model instance for testing."""
    defaults = {
        "cle_interop_ban": cle_interop_ban,
        "numero": 1,
        "rep": None,
        "nom_voie": "Rue Test",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": None,
        "position": None,
    }
    defaults.update(kwargs)
    return Adresse(**defaults)


class TestGetOrCreateAdresse:
    """Tests for get_or_create_adresse with lazy-loading from referentiel."""

    @pytest.mark.asyncio
    async def test_returns_existing_adresse_locally(self, mock_db):
        """ER_ADR_002: If cle_interop_ban exists locally → returned directly."""
        # GIVEN an existing address in the database
        existing = _make_adresse("TEST_LOCAL_001")
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = existing
        mock_db.execute.return_value = mock_result

        # WHEN get_or_create_adresse is called
        result = await adresse_service.get_or_create_adresse(mock_db, "TEST_LOCAL_001")

        # THEN the existing address is returned
        assert result.cle_interop_ban == "TEST_LOCAL_001"
        assert result.numero == 1
        assert result.nom_voie == "Rue Test"

    @pytest.mark.asyncio
    async def test_fetches_from_referentiel_when_not_found_locally(self, mock_db):
        """ER_ADR_003/004: If not found locally → fetched from the referentiel and created."""
        cle_interop_ban = "TEST_REF_001"

        # GIVEN no local address (first() returns None)
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            cle_interop_ban: {
                "cle_interop_ban": cle_interop_ban,
                "numero": 42,
                "rep": "bis",
                "nom_voie": "Rue du Test",
                "code_postal": "69001",
                "code_insee": "69123",
                "nom_commune": "Lyon",
                "nom_ld": None,
                "position": {"type": "Point", "coordinates": [4.8357, 45.7640]},
            }
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresse(
                mock_db, cle_interop_ban
            )

        # THEN the address is created and returned
        assert result.cle_interop_ban == cle_interop_ban
        assert result.numero == 42
        assert result.rep == "bis"
        assert result.nom_voie == "Rue du Test"
        assert result.code_postal == "69001"
        assert result.code_insee == "69123"
        assert result.nom_commune == "Lyon"
        assert result.position is not None  # Position was parsed

        # AND the address was added to the DB session
        mock_db.add.assert_called_once()
        mock_db.flush.assert_called()

    @pytest.mark.asyncio
    async def test_raises_not_found_when_referentiel_returns_empty(self, mock_db):
        """ER_ADR_005: If the referentiel returns nothing → AdresseNotFoundError."""
        cle_interop_ban = "TEST_NOT_FOUND"

        # GIVEN no local address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value={}),  # Empty response
            ),
        ):
            # WHEN/THEN get_or_create_adresse raises AdresseNotFoundError
            with pytest.raises(AdresseNotFoundError) as exc_info:
                await adresse_service.get_or_create_adresse(mock_db, cle_interop_ban)

            assert cle_interop_ban in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_propagates_referentiel_unavailable_error(self, mock_db):
        """ER_ADR_006: If the referentiel is unreachable → error propagated."""
        cle_interop_ban = "TEST_UNAVAILABLE"

        # GIVEN no local address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(
                    side_effect=ReferentielUnavailableError("fetch_adresse_rows")
                ),
            ),
        ):
            with pytest.raises(ReferentielUnavailableError):
                await adresse_service.get_or_create_adresse(mock_db, cle_interop_ban)

    @pytest.mark.asyncio
    async def test_handles_missing_position_in_referentiel_response(self, mock_db):
        """ER_ADR_007: Position can be NULL if the referentiel has none."""
        cle_interop_ban = "TEST_NO_POSITION"

        # GIVEN no local address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            cle_interop_ban: {
                "cle_interop_ban": cle_interop_ban,
                "numero": 10,
                "rep": None,
                "nom_voie": "Avenue Sans Position",
                "code_postal": "33000",
                "code_insee": "33063",
                "nom_commune": "Bordeaux",
                "nom_ld": None,
                # No "position" key
            }
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresse(
                mock_db, cle_interop_ban
            )

        # THEN the address is created with NULL position
        assert result.cle_interop_ban == cle_interop_ban
        assert result.position is None

    @pytest.mark.asyncio
    async def test_handles_none_position_in_referentiel_response(self, mock_db):
        """ER_ADR_007: Position can be NULL when the referentiel stores no position."""
        cle_interop_ban = "TEST_NULL_POSITION"

        # GIVEN no local address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            cle_interop_ban: {
                "cle_interop_ban": cle_interop_ban,
                "numero": 10,
                "rep": None,
                "nom_voie": "Avenue Sans Position",
                "code_postal": "33000",
                "code_insee": "33063",
                "nom_commune": "Bordeaux",
                "nom_ld": None,
                "position": None,  # Explicitly null
            }
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresse(
                mock_db, cle_interop_ban
            )

        # THEN the address is created with NULL position
        assert result.cle_interop_ban == cle_interop_ban
        assert result.position is None

    @pytest.mark.asyncio
    async def test_no_format_validation_on_cle_interop_ban(self, mock_db):
        """ER_ADR_008: No format validation on cle_interop_ban."""
        weird_ban = "12345_ABCD_00001_ter_suffix"

        # GIVEN no local address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            weird_ban: {
                "cle_interop_ban": weird_ban,
                "numero": 1,
                "rep": None,
                "nom_voie": "Some Street",
                "code_postal": "12345",
                "code_insee": "12345",
                "nom_commune": "Nowhere",
            }
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresse(mock_db, weird_ban)

        # THEN it works fine - no format validation
        assert result.cle_interop_ban == weird_ban

    @pytest.mark.asyncio
    async def test_legacy_adressecreate_creates_when_not_found(self, mock_db):
        """Legacy AdresseCreate: creates the address from provided data."""
        # GIVEN no existing address
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        position = GeoJSONPoint(type="Point", coordinates=[2.0, 48.0])
        adresse_input = AdresseCreate(
            cle_interop_ban="LEGACY_001",
            numero=10,
            nom_voie="Rue Legacy",
            code_postal="75000",
            code_insee="75056",
            nom_commune="Paris",
            position=position,
        )

        # WHEN
        result = await adresse_service.get_or_create_adresse(mock_db, adresse_input)

        # THEN
        assert result.cle_interop_ban == "LEGACY_001"
        assert result.numero == 10
        assert result.position is not None
        mock_db.add.assert_called_once()
        mock_db.flush.assert_called_once()

    @pytest.mark.asyncio
    async def test_legacy_adressecreate_returns_existing(self, mock_db):
        """Legacy AdresseCreate: returns existing address if already in DB."""
        # GIVEN an existing address
        existing = _make_adresse("LEGACY_002", numero=99)
        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = existing
        mock_db.execute.return_value = mock_result

        position = GeoJSONPoint(type="Point", coordinates=[2.0, 48.0])
        adresse_input = AdresseCreate(
            cle_interop_ban="LEGACY_002",
            numero=10,
            nom_voie="Rue Legacy",
            code_postal="75000",
            code_insee="75056",
            nom_commune="Paris",
            position=position,
        )

        # WHEN
        result = await adresse_service.get_or_create_adresse(mock_db, adresse_input)

        # THEN existing address returned (not overwritten)
        assert result.numero == 99
        mock_db.add.assert_not_called()


class TestGetOrCreateAdressesBulk:
    """Tests for get_or_create_adresses_bulk."""

    @pytest.mark.asyncio
    async def test_empty_set_returns_empty_dict(self, mock_db):
        """Empty input → empty result, no DB query."""
        result = await adresse_service.get_or_create_adresses_bulk(mock_db, set())
        assert result == {}
        mock_db.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_local_lookup_is_chunked_beyond_bind_limit(
        self, mock_db, monkeypatch
    ):
        """GIVEN more keys than the per-statement chunk size, all found locally
        WHEN get_or_create_adresses_bulk runs
        THEN the local lookup is split into several SELECT statements (each
        below PostgreSQL's 65535 bind-parameter limit) and no referentiel call is made."""
        monkeypatch.setattr(adresse_service, "MAX_KEYS_PER_SELECT", 2)

        keys = [f"ADR_{i}" for i in range(5)]
        existing = [_make_adresse(key) for key in keys]

        results = []
        for found in (existing[0:2], existing[2:4], existing[4:5]):
            chunk_result = MagicMock()
            chunk_result.scalars.return_value.all.return_value = found
            results.append(chunk_result)
        mock_db.execute = AsyncMock(side_effect=results)

        with (
            patch("app.services.adresse.fetch_adresses_data") as mock_fetch,
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, set(keys)
            )

        assert set(result) == set(keys)
        # 5 keys / chunk size 2 → 3 SELECT statements, no referentiel call.
        assert mock_db.execute.await_count == 3
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_all_found_locally_no_referentiel_call(self, mock_db):
        """All keys exist locally → no referentiel call, all returned."""
        existing = [
            _make_adresse("ADR_001"),
            _make_adresse("ADR_002"),
        ]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = existing
        mock_db.execute.return_value = mock_result

        with (
            patch("app.services.adresse.fetch_adresses_data") as mock_fetch,
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, {"ADR_001", "ADR_002"}
            )

        assert len(result) == 2
        assert "ADR_001" in result
        assert "ADR_002" in result
        # No referentiel call needed
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_some_found_locally_some_from_referentiel(self, mock_db):
        """Some keys exist locally, missing ones fetched from the referentiel."""
        # GIVEN ADR_001 exists locally
        existing = [_make_adresse("ADR_001")]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = existing
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            "ADR_002": {
                "cle_interop_ban": "ADR_002",
                "numero": 42,
                "rep": None,
                "nom_voie": "Rue du Référentiel",
                "code_postal": "69001",
                "code_insee": "69123",
                "nom_commune": "Lyon",
                "nom_ld": None,
            }
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ) as mock_fetch,
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, {"ADR_001", "ADR_002"}
            )

        assert len(result) == 2
        assert "ADR_001" in result
        assert "ADR_002" in result
        assert result["ADR_002"].nom_voie == "Rue du Référentiel"
        # The referentiel is queried for the missing keys only
        mock_fetch.assert_called_once()
        call_args = mock_fetch.call_args.kwargs
        assert call_args["cle_interop_bans"] == {"ADR_002"}

    @pytest.mark.asyncio
    async def test_all_missing_fetched_from_referentiel(self, mock_db):
        """All keys missing → all fetched from the referentiel in one call."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            "ADR_A": {
                "cle_interop_ban": "ADR_A",
                "numero": 1,
                "nom_voie": "Rue A",
                "code_postal": "75001",
                "code_insee": "75056",
                "nom_commune": "Paris",
            },
            "ADR_B": {
                "cle_interop_ban": "ADR_B",
                "numero": 2,
                "nom_voie": "Rue B",
                "code_postal": "75002",
                "code_insee": "75056",
                "nom_commune": "Paris",
            },
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ) as mock_fetch,
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, {"ADR_A", "ADR_B"}
            )

        assert len(result) == 2
        assert result["ADR_A"].nom_voie == "Rue A"
        assert result["ADR_B"].nom_voie == "Rue B"
        # Both created in DB
        assert mock_db.add.call_count == 2
        mock_db.flush.assert_called()
        # Single referentiel query with both keys
        mock_fetch.assert_called_once()
        call_args = mock_fetch.call_args.kwargs
        assert call_args["cle_interop_bans"] == {"ADR_A", "ADR_B"}

    @pytest.mark.asyncio
    async def test_referentiel_error_propagates(self, mock_db):
        """A referentiel failure is not swallowed."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_result

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(
                    side_effect=ReferentielUnavailableError("fetch_adresse_rows")
                ),
            ),
        ):
            with pytest.raises(ReferentielUnavailableError):
                await adresse_service.get_or_create_adresses_bulk(
                    mock_db, {"ADR_ERROR"}
                )

    @pytest.mark.asyncio
    async def test_referentiel_returns_partial_results(self, mock_db):
        """The referentiel returns only some of the requested keys → missing ones omitted."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_result

        # The referentiel only returns ADR_FOUND, not ADR_NOT_FOUND
        mock_addr_data = {
            "ADR_FOUND": {
                "cle_interop_ban": "ADR_FOUND",
                "numero": 1,
                "nom_voie": "Rue Found",
                "code_postal": "75001",
                "code_insee": "75056",
                "nom_commune": "Paris",
            },
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, {"ADR_FOUND", "ADR_NOT_FOUND"}
            )

        # Only the found address is returned
        assert len(result) == 1
        assert "ADR_FOUND" in result
        assert "ADR_NOT_FOUND" not in result

    @pytest.mark.asyncio
    async def test_handles_position_in_bulk(self, mock_db):
        """Position is parsed correctly for bulk-fetched addresses."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_result

        mock_addr_data = {
            "ADR_POS": {
                "cle_interop_ban": "ADR_POS",
                "numero": 1,
                "nom_voie": "Rue With Position",
                "code_postal": "75001",
                "code_insee": "75056",
                "nom_commune": "Paris",
                "position": {"type": "Point", "coordinates": [2.3522, 48.8566]},
            },
            "ADR_NO_POS": {
                "cle_interop_ban": "ADR_NO_POS",
                "numero": 2,
                "nom_voie": "Rue No Position",
                "code_postal": "75002",
                "code_insee": "75056",
                "nom_commune": "Paris",
                # No position key
            },
        }

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value=mock_addr_data),
            ),
        ):
            result = await adresse_service.get_or_create_adresses_bulk(
                mock_db, {"ADR_POS", "ADR_NO_POS"}
            )

        assert result["ADR_POS"].position is not None
        assert result["ADR_NO_POS"].position is None


class TestApplySingleAdresseType:
    """Tests for apply_single_adresse_type."""

    def test_ban_address_clears_manual_address_only(self):
        data = {"adresse_principale_id": "75056_BAN_00001"}

        adresse_service.apply_single_adresse_type(data)

        assert data == {
            "adresse_principale_id": "75056_BAN_00001",
            "adresse_manuelle": None,
        }

    def test_manual_address_clears_ban_and_import_addresses(self):
        data = {"adresse_manuelle": "Lieu-dit Les Granges"}

        adresse_service.apply_single_adresse_type(data)

        assert data == {
            "adresse_manuelle": "Lieu-dit Les Granges",
            "adresse_principale_id": None,
            "adresse_label_import": None,
            "code_postal_import": None,
            "nom_commune_import": None,
        }

    def test_no_address_in_payload_leaves_data_untouched(self):
        data = {"nom": "Site"}

        adresse_service.apply_single_adresse_type(data)

        assert data == {"nom": "Site"}
