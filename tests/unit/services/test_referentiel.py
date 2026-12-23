"""Unit tests for the referentiel facade.

The SQL itself is pinned against a real database in
``tests/integration/db/test_referentiel_repository.py``. What is tested here is
the facade: which repository call each lookup makes, with which arguments and
on which session, and the data semantics it derives from the rows — an unknown
key is absent from the answer and becomes a 400 / 404 / 422, while an
unreadable table propagates as ``ReferentielUnavailableError`` (503).
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from shapely.geometry import Point as ShapelyPoint
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.referentiel import (
    MultipleFamiliesError,
    ParcelleNotFoundError,
    ReferentielParcelleNoReferencesProvidedError,
    ReferentielParcelleNotFoundError,
    ReferentielRnbNoIdsProvidedError,
    ReferentielUnavailableError,
    SingleFamilyRequiredError,
)
from app.schemas.referentiel import (
    RNB_IN_POLYGON_AREA_RATIO,
    RNBS_FOR_EMPRISE_LIMIT,
)
from app.services import (
    referentiel as referentiel_service,
    referentiel_repository,
)


#: The geometry the spatial queries are called with; only its identity and its
#: bounds matter here (the SQL semantics are tested against PostGIS).
GEOM = ShapelyPoint(-0.1082, 47.2532).buffer(0.0005)

RNB_ROW = {
    "rnb_id": "KBS5HCP845M7",
    "position": {"type": "Point", "coordinates": [2.29, 48.83]},
    "emprise": None,
    "cle_interop_ban": ["75115_8669_00003"],
    "hauteur": 1200,
}

ADRESSE_ROW = {
    "cle_interop_ban": "75115_8669_00003",
    "numero": 3,
    "rep": None,
    "nom_voie": "Rue Saint-Lambert",
    "code_postal": "75015",
    "code_insee": "75115",
    "nom_commune": "Paris 15e Arrondissement",
    "nom_ld": None,
    "position": {"type": "Point", "coordinates": [2.29, 48.83]},
}

#: A square emprise, ~50 m wide, around the RNB position.
EMPRISE = {
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [2.2899, 48.8299],
                [2.2901, 48.8299],
                [2.2901, 48.8301],
                [2.2899, 48.8301],
                [2.2899, 48.8299],
            ]
        ]
    ],
}


@pytest.fixture
def session() -> AsyncMock:
    """The session a consumer passes: the facade must use it as-is."""
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def repository(monkeypatch):
    """Patch every referentiel repository call of the facade."""
    mock = AsyncMock(spec=referentiel_repository)
    mock.fetch_rnb_rows.return_value = []
    mock.fetch_adresse_rows.return_value = []
    mock.fetch_parcelle_rows.return_value = []
    mock.fetch_linked_address_rows.return_value = []
    mock.fetch_addresses_around_rows.return_value = []
    mock.fetch_rnbs_for_emprise_rows.return_value = []
    for name in (
        "fetch_rnb_rows",
        "fetch_adresse_rows",
        "fetch_parcelle_rows",
        "fetch_linked_address_rows",
        "fetch_addresses_around_rows",
        "fetch_rnbs_for_emprise_rows",
        "referentiel_tables_loaded",
    ):
        monkeypatch.setattr(referentiel_repository, name, getattr(mock, name))
    return mock


class TestSessionHandling:
    """The session of the request rides the read; a bare call opens one."""

    async def test_the_callers_session_is_used(self, repository, session):
        await referentiel_service.fetch_rnb_data(["KBS5HCP845M7"], session=session)

        assert repository.fetch_rnb_rows.await_args.args[0] is session

    async def test_a_call_without_a_session_opens_a_short_lived_one(self, repository):
        own_session = AsyncMock(spec=AsyncSession)

        @asynccontextmanager
        async def own_scope():
            yield own_session

        with patch("app.services.referentiel.session_scope", own_scope):
            await referentiel_service.fetch_rnb_data(["KBS5HCP845M7"])

        assert repository.fetch_rnb_rows.await_args.args[0] is own_session

    async def test_the_caller_session_is_never_closed(self, repository, session):
        await referentiel_service.fetch_adresses_data(
            {"75115_8669_00003"}, session=session
        )

        session.close.assert_not_awaited()


class TestFetchRnbData:
    async def test_no_id_is_a_400_and_no_query(self, repository):
        with pytest.raises(ReferentielRnbNoIdsProvidedError):
            await referentiel_service.fetch_rnb_data([])

        repository.fetch_rnb_rows.assert_not_awaited()

    async def test_returns_the_rows_of_the_repository(self, repository, session):
        repository.fetch_rnb_rows.return_value = [RNB_ROW]

        rows = await referentiel_service.fetch_rnb_data(
            ["KBS5HCP845M7"], session=session
        )

        assert rows == [RNB_ROW]
        repository.fetch_rnb_rows.assert_awaited_once_with(session, ["KBS5HCP845M7"])

    async def test_an_unreadable_table_propagates(self, repository, session):
        repository.fetch_rnb_rows.side_effect = ReferentielUnavailableError("fetch_rnb")

        with pytest.raises(ReferentielUnavailableError):
            await referentiel_service.fetch_rnb_data(["KBS5HCP845M7"], session=session)


class TestFetchAdressesData:
    async def test_keys_the_answer_by_cle_interop_ban(self, repository, session):
        repository.fetch_adresse_rows.return_value = [ADRESSE_ROW]

        data = await referentiel_service.fetch_adresses_data(
            {"75115_8669_00003"}, session=session
        )

        assert data == {"75115_8669_00003": ADRESSE_ROW}

    async def test_an_empty_key_set_queries_nothing(self, repository, session):
        assert (
            await referentiel_service.fetch_adresses_data(set(), session=session) == {}
        )

        repository.fetch_adresse_rows.assert_not_awaited()


class TestFetchParcellesData:
    async def test_returns_the_rows_unknown_references_absent(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]

        rows = await referentiel_service.fetch_parcelles_data(
            ["180350000C0509", "180350000C0508"], session=session
        )

        assert [row["reference_cadastrale"] for row in rows] == ["180350000C0509"]

    async def test_an_empty_reference_list_queries_nothing(self, repository, session):
        assert await referentiel_service.fetch_parcelles_data([], session=session) == []

        repository.fetch_parcelle_rows.assert_not_awaited()


class TestGetRnbByIds:
    async def test_correlates_buildings_and_their_addresses(self, repository, session):
        repository.fetch_rnb_rows.return_value = [RNB_ROW]
        repository.fetch_adresse_rows.return_value = [ADRESSE_ROW]

        items = await referentiel_service.get_rnb_by_ids(
            ["KBS5HCP845M7"], session=session
        )

        assert len(items) == 1
        assert items[0].rnb_id == "KBS5HCP845M7"
        assert items[0].hauteur == 1200
        assert [adresse.cle_interop_ban for adresse in items[0].adresses] == [
            "75115_8669_00003"
        ]
        # The addresses are fetched for the keys the buildings carry.
        assert repository.fetch_adresse_rows.await_args.args[1] == ["75115_8669_00003"]

    async def test_an_unknown_id_is_an_empty_answer(self, repository, session):
        assert await referentiel_service.get_rnb_by_ids(["NOPE"], session=session) == []

    async def test_no_address_is_left_unmatched(self, repository, session):
        repository.fetch_rnb_rows.return_value = [RNB_ROW]
        repository.fetch_adresse_rows.return_value = []

        items = await referentiel_service.get_rnb_by_ids(
            ["KBS5HCP845M7"], session=session
        )

        assert items[0].adresses == []


class TestGetParcellesByReferences:
    async def test_no_reference_is_a_400(self, repository, session):
        with pytest.raises(ReferentielParcelleNoReferencesProvidedError):
            await referentiel_service.get_parcelles_by_references([], session=session)

    async def test_maps_reference_and_emprise(self, repository, session):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]

        items = await referentiel_service.get_parcelles_by_references(
            ["180350000C0509"], session=session
        )

        assert [item.reference_cadastrale for item in items] == ["180350000C0509"]
        assert items[0].emprise is not None

    async def test_a_parcelle_without_emprise_keeps_a_null_geometry(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": None}
        ]

        items = await referentiel_service.get_parcelles_by_references(
            ["180350000C0509"], session=session
        )

        assert items[0].emprise is None


class TestGetParcelleByReference:
    async def test_returns_the_emprise_its_bbox_and_an_inner_point(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]

        detail = await referentiel_service.get_parcelle_by_reference(
            "180350000C0509", session=session
        )

        assert detail.reference_cadastrale == "180350000C0509"
        assert detail.bbox == pytest.approx([2.2899, 48.8299, 2.2901, 48.8301])
        lon, lat = detail.centroid.coordinates
        assert 2.2899 <= lon <= 2.2901
        assert 48.8299 <= lat <= 48.8301

    async def test_an_unknown_reference_is_a_404(self, repository, session):
        with pytest.raises(ReferentielParcelleNotFoundError):
            await referentiel_service.get_parcelle_by_reference(
                "180350000C9999", session=session
            )

    async def test_a_known_reference_without_emprise_is_a_404(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": None}
        ]

        with pytest.raises(ReferentielParcelleNotFoundError):
            await referentiel_service.get_parcelle_by_reference(
                "180350000C0509", session=session
            )


class TestGetRnbsForParcelle:
    async def test_serves_the_buildings_nearest_first(self, repository, session):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]
        repository.fetch_rnbs_for_emprise_rows.return_value = [
            {"rnb_id": "RNB_B"},
            {"rnb_id": "RNB_A"},
        ]
        repository.fetch_rnb_rows.return_value = [
            {**RNB_ROW, "rnb_id": "RNB_A"},
            {**RNB_ROW, "rnb_id": "RNB_B"},
        ]

        items = await referentiel_service.get_rnbs_for_parcelle(
            "180350000C0509", session=session
        )

        assert [item.rnb_id for item in items] == ["RNB_B", "RNB_A"]
        # The discovery asks for the cap the endpoint documents, one row more
        # so a full page can be told from a truncated one.
        discovery = repository.fetch_rnbs_for_emprise_rows.await_args
        assert discovery.args[2] == RNB_IN_POLYGON_AREA_RATIO
        assert discovery.args[3] == RNBS_FOR_EMPRISE_LIMIT + 1

    async def test_a_parcelle_without_building_returns_an_empty_list(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]

        assert (
            await referentiel_service.get_rnbs_for_parcelle(
                "180350000C0509", session=session
            )
            == []
        )

    async def test_a_discovered_building_missing_from_the_details_is_dropped(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "180350000C0509", "emprise": EMPRISE}
        ]
        repository.fetch_rnbs_for_emprise_rows.return_value = [
            {"rnb_id": "RNB_A"},
            {"rnb_id": "RNB_GONE"},
        ]
        repository.fetch_rnb_rows.return_value = [{**RNB_ROW, "rnb_id": "RNB_A"}]

        items = await referentiel_service.get_rnbs_for_parcelle(
            "180350000C0509", session=session
        )

        assert [item.rnb_id for item in items] == ["RNB_A"]


class TestFetchRnbEmprisesBatch:
    async def test_maps_every_id_to_its_emprise(self, repository, session):
        repository.fetch_rnb_rows.return_value = [
            {**RNB_ROW, "rnb_id": "RNB_A", "emprise": EMPRISE},
            {**RNB_ROW, "rnb_id": "RNB_B", "emprise": None},
        ]

        emprises = await referentiel_service.fetch_rnb_emprises_batch(
            ["RNB_A", "RNB_B", "RNB_UNKNOWN"], session=session
        )

        assert set(emprises) == {"RNB_A"}

    async def test_an_empty_list_queries_nothing(self, repository, session):
        assert (
            await referentiel_service.fetch_rnb_emprises_batch([], session=session)
            == {}
        )

        repository.fetch_rnb_rows.assert_not_awaited()

    async def test_an_unreadable_table_propagates(self, repository, session):
        """There is no partial answer to fall back on."""
        repository.fetch_rnb_rows.side_effect = ReferentielUnavailableError("fetch_rnb")

        with pytest.raises(ReferentielUnavailableError):
            await referentiel_service.fetch_rnb_emprises_batch(
                ["RNB_A"], session=session
            )


class TestFetchParcellesEmprisesBatch:
    async def test_separates_known_references_from_their_emprises(
        self, repository, session
    ):
        repository.fetch_parcelle_rows.return_value = [
            {"reference_cadastrale": "REF_A", "emprise": EMPRISE},
            {"reference_cadastrale": "REF_NO_EMPRISE", "emprise": None},
        ]

        result = await referentiel_service.fetch_parcelles_emprises_batch(
            ["REF_A", "REF_NO_EMPRISE", "REF_UNKNOWN"], session=session
        )

        assert set(result.emprises) == {"REF_A"}
        assert result.known_refs == {"REF_A", "REF_NO_EMPRISE"}
        # The query is all or nothing: no reference is ever left unverified.
        assert result.failed_refs == set()

    async def test_unprintable_references_are_reported_as_unknown(
        self, repository, session
    ):
        """A reference carrying a newline cannot exist in the referentiel."""
        repository.fetch_parcelle_rows.return_value = []

        result = await referentiel_service.fetch_parcelles_emprises_batch(
            ["REF\nBROKEN", "REF_UNKNOWN"], session=session
        )

        assert result.known_refs == set()
        assert result.failed_refs == set()
        assert repository.fetch_parcelle_rows.await_args.args[1] == ["REF_UNKNOWN"]

    async def test_an_empty_list_queries_nothing(self, repository, session):
        result = await referentiel_service.fetch_parcelles_emprises_batch(
            [], session=session
        )

        assert (result.emprises, result.known_refs) == ({}, set())
        repository.fetch_parcelle_rows.assert_not_awaited()

    async def test_an_unreadable_table_propagates(self, repository, session):
        repository.fetch_parcelle_rows.side_effect = ReferentielUnavailableError(
            "fetch_parcelle"
        )

        with pytest.raises(ReferentielUnavailableError):
            await referentiel_service.fetch_parcelles_emprises_batch(
                ["REF_A"], session=session
            )


class TestSpatialQueries:
    """The three suggestion queries are thin delegations to the repository."""

    async def test_linked_addresses_need_no_query_without_rnb_ids(
        self, repository, session
    ):
        assert (
            await referentiel_service.fetch_linked_addresses([], GEOM, session=session)
            == []
        )

        repository.fetch_linked_address_rows.assert_not_awaited()

    async def test_linked_addresses_delegate(self, repository, session):
        repository.fetch_linked_address_rows.return_value = [
            {**ADRESSE_ROW, "rnb_id": "RNB_A", "distance_m": 0.0}
        ]

        rows = await referentiel_service.fetch_linked_addresses(
            ["RNB_A"], GEOM, session=session
        )

        assert len(rows) == 1
        assert repository.fetch_linked_address_rows.await_args.args == (
            session,
            ["RNB_A"],
            GEOM,
        )

    async def test_addresses_around_delegate_every_parameter(self, repository, session):
        await referentiel_service.fetch_addresses_around(
            GEOM,
            50,
            10,
            ["BAN_EXCLUDED"],
            session=session,
        )

        assert repository.fetch_addresses_around_rows.await_args.args == (
            session,
            GEOM,
            50,
            10,
            ["BAN_EXCLUDED"],
        )

    async def test_rnbs_for_emprise_delegate_and_keep_the_cap(
        self, repository, session
    ):
        repository.fetch_rnbs_for_emprise_rows.return_value = [{"rnb_id": "RNB_A"}]

        rows = await referentiel_service.fetch_rnbs_for_emprise(
            GEOM, RNB_IN_POLYGON_AREA_RATIO, 10, session=session
        )

        assert rows == [{"rnb_id": "RNB_A"}]
        # One row more than asked for: a full page is only a truncation if
        # something was left behind it.
        assert repository.fetch_rnbs_for_emprise_rows.await_args.args == (
            session,
            GEOM,
            RNB_IN_POLYGON_AREA_RATIO,
            11,
        )

    async def test_a_full_page_is_truncated_and_reported(
        self, repository, session, caplog
    ):
        repository.fetch_rnbs_for_emprise_rows.return_value = [
            {"rnb_id": f"RNB_{index}"} for index in range(11)
        ]

        with caplog.at_level("WARNING"):
            rows = await referentiel_service.fetch_rnbs_for_emprise(
                GEOM, RNB_IN_POLYGON_AREA_RATIO, 10, session=session
            )

        assert len(rows) == 10
        assert "10-row cap" in caplog.text


class TestCheckReferentielReady:
    """The startup guard: a process may not boot on unusable tables."""

    @pytest.fixture(autouse=True)
    def _own_session(self):
        """The guard opens a short-lived session: give it one."""

        @asynccontextmanager
        async def own_scope(factory=None):
            yield AsyncMock(spec=AsyncSession)

        with patch("app.services.referentiel.session_scope", own_scope):
            yield

    async def test_a_loaded_dataset_passes(self, repository):
        repository.referentiel_tables_loaded.return_value = {
            "rnb": True,
            "adresse": True,
            "parcelle": True,
        }

        await referentiel_service.check_referentiel_ready()

    async def test_an_empty_table_refuses_to_boot(self, repository):
        repository.referentiel_tables_loaded.return_value = {
            "rnb": True,
            "adresse": False,
            "parcelle": True,
        }

        with pytest.raises(RuntimeError) as excinfo:
            await referentiel_service.check_referentiel_ready()

        assert "referentiel_adresse" in str(excinfo.value)

    async def test_an_unreadable_table_refuses_to_boot(self, repository):
        repository.referentiel_tables_loaded.side_effect = ReferentielUnavailableError(
            "referentiel_tables_loaded"
        )

        with pytest.raises(RuntimeError) as excinfo:
            await referentiel_service.check_referentiel_ready()

        assert "cannot be read" in str(excinfo.value)


class TestTransformRnbResponse:
    """Tests for transform_rnb_response function."""

    def test_transform_rnb_response_success(self):
        """Test successful transformation of RNB and address data."""
        rnb_data = [
            {
                "rnb_id": "KBS5HCP845M7",
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
                "emprise": None,
                "cle_interop_ban": ["75115_8669_00003"],
            }
        ]

        adresse_data = {
            "75115_8669_00003": {
                "cle_interop_ban": "75115_8669_00003",
                "numero": 3,
                "rep": None,
                "nom_voie": "Rue Saint-Lambert",
                "code_postal": "75015",
                "code_insee": "75115",
                "nom_commune": "Paris 15e Arrondissement",
                "nom_ld": None,
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
            }
        }

        result = referentiel_service.transform_rnb_response(rnb_data, adresse_data)

        assert len(result) == 1
        assert result[0].rnb_id == "KBS5HCP845M7"
        assert len(result[0].adresses) == 1
        assert result[0].adresses[0].numero == 3

    def test_transform_rnb_response_missing_address(self):
        """Test transformation when address data is missing."""
        rnb_data = [
            {
                "rnb_id": "KBS5HCP845M7",
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
                "emprise": None,
                "cle_interop_ban": ["75115_8669_00003", "MISSING_BAN"],
            }
        ]

        adresse_data = {
            "75115_8669_00003": {
                "cle_interop_ban": "75115_8669_00003",
                "numero": 3,
                "rep": None,
                "nom_voie": "Rue Saint-Lambert",
                "code_postal": "75015",
                "code_insee": "75115",
                "nom_commune": "Paris 15e Arrondissement",
                "nom_ld": None,
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
            }
        }

        result = referentiel_service.transform_rnb_response(rnb_data, adresse_data)

        assert len(result) == 1
        assert len(result[0].adresses) == 1

    def test_transform_rnb_response_with_emprise(self):
        """Test transformation with emprise data."""
        rnb_data = [
            {
                "rnb_id": "KBS5HCP845M7",
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
                "emprise": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [
                            [
                                [2.29, 48.83],
                                [2.30, 48.83],
                                [2.30, 48.84],
                                [2.29, 48.84],
                                [2.29, 48.83],
                            ]
                        ]
                    ],
                },
                "cle_interop_ban": [],
            }
        ]

        result = referentiel_service.transform_rnb_response(rnb_data, {})

        assert len(result) == 1
        assert result[0].emprise is not None
        assert result[0].emprise.type == "MultiPolygon"

    def test_transform_rnb_response_maps_the_height(self):
        """``hauteur`` is relayed from the referentiel row, unchanged."""
        rnb_data = [
            {
                "rnb_id": "KBS5HCP845M7",
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
                "emprise": None,
                "cle_interop_ban": [],
                "hauteur": 1200,
            }
        ]

        result = referentiel_service.transform_rnb_response(rnb_data, {})

        assert result[0].hauteur == 1200
        # same field name in the payload the front receives
        assert result[0].model_dump(by_alias=True)["hauteur"] == 1200

    def test_transform_rnb_response_height_is_null_when_absent(self):
        """The column is nullable, and absent from older rows/fixtures."""
        rnb_data = [
            {
                "rnb_id": "KBS5HCP845M7",
                "position": {"type": "Point", "coordinates": [2.29, 48.83]},
                "emprise": None,
                "cle_interop_ban": [],
            }
        ]

        result = referentiel_service.transform_rnb_response(rnb_data, {})

        assert result[0].hauteur is None


class TestChunkList:
    """Tests for chunk_list helper."""

    def test_chunk_empty_list(self):
        assert referentiel_service.chunk_list([], 500) == []

    def test_chunk_single_item(self):
        assert referentiel_service.chunk_list(["A"], 500) == [["A"]]

    def test_chunk_exact_multiple(self):
        result = referentiel_service.chunk_list(["A", "B", "C", "D"], 2)
        assert result == [["A", "B"], ["C", "D"]]

    def test_chunk_uneven(self):
        result = referentiel_service.chunk_list(["A", "B", "C"], 2)
        assert result == [["A", "B"], ["C"]]

    def test_chunk_one_big_chunk(self):
        items = ["X"] * 10
        result = referentiel_service.chunk_list(items, 100)
        assert len(result) == 1
        assert len(result[0]) == 10


class TestDetectSingleFamily:
    """Tests for detect_single_family helper."""

    def test_returns_the_only_provided_family(self):
        family = referentiel_service.detect_single_family(
            rnbId=None, parcelle="940800000C0051"
        )

        assert family == "parcelle"

    def test_raises_when_every_family_is_empty(self):
        with pytest.raises(SingleFamilyRequiredError) as exc_info:
            referentiel_service.detect_single_family(rnbId=[], parcelle=None)

        assert exc_info.value.families == ["rnbId", "parcelle"]
        assert "rnbId, parcelle" in exc_info.value.message

    def test_raises_when_several_families_are_provided(self):
        with pytest.raises(MultipleFamiliesError) as exc_info:
            referentiel_service.detect_single_family(
                rnbId=["KBS5HCP845M7"],
                reference=["940800000C0051"],
                emprise=None,
            )

        assert exc_info.value.families == ["rnbId", "reference"]
        assert "reference, rnbId" in exc_info.value.message


class TestGeojsonEmpriseToWkb:
    """Tests for _geojson_emprise_to_wkb helper."""

    def test_none_returns_none(self):
        assert referentiel_service._geojson_emprise_to_wkb(None) is None

    def test_valid_multipolygon(self):
        from geoalchemy2 import WKBElement

        data = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.29, 48.83],
                        [2.30, 48.83],
                        [2.30, 48.84],
                        [2.29, 48.84],
                        [2.29, 48.83],
                    ]
                ]
            ],
        }
        result = referentiel_service._geojson_emprise_to_wkb(data)
        assert isinstance(result, WKBElement)

    def test_ignores_crs_field(self):
        from geoalchemy2 import WKBElement

        data = {
            "type": "MultiPolygon",
            "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
            "coordinates": [
                [
                    [
                        [2.29, 48.83],
                        [2.30, 48.83],
                        [2.30, 48.84],
                        [2.29, 48.84],
                        [2.29, 48.83],
                    ]
                ]
            ],
        }
        result = referentiel_service._geojson_emprise_to_wkb(data)
        assert isinstance(result, WKBElement)

    @pytest.mark.parametrize(
        "data",
        [
            # Two-point ring: shapely refuses to build a linearring.
            {"type": "MultiPolygon", "coordinates": [[[[2.29, 48.83], [2.3, 48.84]]]]},
            # Empty polygon part mixed with a valid one: shapely raises IndexError.
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [],
                    [
                        [
                            [2.29, 48.83],
                            [2.3, 48.83],
                            [2.3, 48.84],
                            [2.29, 48.83],
                        ]
                    ],
                ],
            },
        ],
    )
    def test_degenerate_geojson_is_skipped_not_raised(self, data, caplog):
        """A malformed API payload must be skipped (None), never crash the caller."""
        assert referentiel_service._geojson_emprise_to_wkb(data) is None
        assert "invalide" in caplog.text

    def test_empty_geojson_is_skipped_as_absent(self):
        """An empty emprise carries no surface: it counts as no emprise."""
        data = {"type": "MultiPolygon", "coordinates": []}

        assert referentiel_service._geojson_emprise_to_wkb(data) is None


class TestComputeEmpriseUnion:
    """Tests for compute_emprise_union helper."""

    def test_empty_list_returns_none(self):
        assert referentiel_service.compute_emprise_union([]) is None

    def test_single_element_returns_same(self):
        data = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.29, 48.83],
                        [2.30, 48.83],
                        [2.30, 48.84],
                        [2.29, 48.84],
                        [2.29, 48.83],
                    ]
                ]
            ],
        }
        wkb = referentiel_service._geojson_emprise_to_wkb(data)
        result = referentiel_service.compute_emprise_union([wkb])
        assert result is not None
        from geoalchemy2 import WKBElement

        assert isinstance(result, WKBElement)

    def test_two_elements_union(self):
        data1 = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.0, 48.0],
                        [2.1, 48.0],
                        [2.1, 48.1],
                        [2.0, 48.1],
                        [2.0, 48.0],
                    ]
                ]
            ],
        }
        data2 = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.05, 48.05],
                        [2.15, 48.05],
                        [2.15, 48.15],
                        [2.05, 48.15],
                        [2.05, 48.05],
                    ]
                ]
            ],
        }
        wkb1 = referentiel_service._geojson_emprise_to_wkb(data1)
        wkb2 = referentiel_service._geojson_emprise_to_wkb(data2)
        result = referentiel_service.compute_emprise_union([wkb1, wkb2])
        assert result is not None
        from geoalchemy2 import WKBElement

        assert isinstance(result, WKBElement)


class TestComputeEmpriseUnionForRefs:
    """Tests for the compute_emprise_union_for_refs helper."""

    def test_no_reference_with_emprise_returns_none(self):
        assert referentiel_service.compute_emprise_union_for_refs([], {}) is None

    def test_unknown_refs_are_ignored(self):
        wkb = referentiel_service._geojson_emprise_to_wkb(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]]
                ],
            }
        )
        result = referentiel_service.compute_emprise_union_for_refs(
            ["UNKNOWN_REF"], {"KNOWN_REF": wkb}
        )
        assert result is None

    def test_returns_emprise_of_single_known_ref(self):
        wkb = referentiel_service._geojson_emprise_to_wkb(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]]
                ],
            }
        )
        result = referentiel_service.compute_emprise_union_for_refs(
            ["REF_A", "REF_UNKNOWN"], {"REF_A": wkb}
        )
        assert result is wkb

    def test_unions_emprises_of_multiple_refs(self):
        wkb1 = referentiel_service._geojson_emprise_to_wkb(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]]
                ],
            }
        )
        wkb2 = referentiel_service._geojson_emprise_to_wkb(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[3.0, 48.0], [3.1, 48.0], [3.1, 48.1], [3.0, 48.1], [3.0, 48.0]]]
                ],
            }
        )
        result = referentiel_service.compute_emprise_union_for_refs(
            ["REF_B", "REF_A"], {"REF_A": wkb1, "REF_B": wkb2}
        )
        from geoalchemy2 import WKBElement

        assert isinstance(result, WKBElement)


class TestComputeEmpriseFromParcelles:
    """Tests for compute_emprise_from_parcelles (site CRUD emprise)."""

    @pytest.mark.asyncio
    async def test_empty_references_returns_none_without_fetch(self):
        fetch_mock = AsyncMock()
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            result = await referentiel_service.compute_emprise_from_parcelles([])

        assert result is None
        fetch_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_union_of_fetched_emprises(self):
        wkb = referentiel_service._geojson_emprise_to_wkb(
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]]
                ],
            }
        )
        fetch_mock = AsyncMock(
            return_value=referentiel_service.ParcelleEmprisesResult(
                emprises={"REF_A": wkb}, known_refs={"REF_A"}, failed_refs=set()
            )
        )
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            result = await referentiel_service.compute_emprise_from_parcelles(["REF_A"])

        assert result is wkb
        fetch_mock.assert_awaited_once_with(["REF_A"], session=None)

    @pytest.mark.asyncio
    async def test_known_refs_without_geometry_return_none(self):
        """A referentiel-known parcelle without geometry is valid: no raise."""
        fetch_mock = AsyncMock(
            return_value=referentiel_service.ParcelleEmprisesResult(
                emprises={}, known_refs={"REF_A"}, failed_refs=set()
            )
        )
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            result = await referentiel_service.compute_emprise_from_parcelles(["REF_A"])

        assert result is None

    @pytest.mark.asyncio
    async def test_unknown_refs_raise_parcelle_not_found(self):
        """The referentiel answered but does not know the reference: 422."""
        fetch_mock = AsyncMock(
            return_value=referentiel_service.ParcelleEmprisesResult(
                emprises={}, known_refs=set(), failed_refs=set()
            )
        )
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            with pytest.raises(ParcelleNotFoundError) as excinfo:
                await referentiel_service.compute_emprise_from_parcelles(["REF_A"])

        assert "REF_A" in str(excinfo.value.message)
        assert excinfo.value.status_code == 422

    @pytest.mark.asyncio
    async def test_mixed_known_and_unknown_refs_raise_parcelle_not_found(self):
        """One unknown reference invalidates the whole request."""
        fetch_mock = AsyncMock(
            return_value=referentiel_service.ParcelleEmprisesResult(
                emprises={}, known_refs={"REF_KNOWN"}, failed_refs=set()
            )
        )
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            with pytest.raises(ParcelleNotFoundError) as excinfo:
                await referentiel_service.compute_emprise_from_parcelles(
                    ["REF_KNOWN", "REF_UNKNOWN"]
                )

        assert "REF_UNKNOWN" in str(excinfo.value.message)
        assert "REF_KNOWN" not in str(excinfo.value.message)

    @pytest.mark.asyncio
    async def test_an_unreadable_table_propagates(self):
        """A referentiel failure must abort the caller's transaction."""
        fetch_mock = AsyncMock(
            side_effect=ReferentielUnavailableError("fetch_parcelle")
        )
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch", fetch_mock
        ):
            with pytest.raises(ReferentielUnavailableError):
                await referentiel_service.compute_emprise_from_parcelles(["REF_A"])
