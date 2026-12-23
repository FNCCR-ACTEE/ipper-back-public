"""The committed dataset, asked the questions the front-end e2e asks.

``app/fixtures/referentiel/dataset.json`` is what an environment with no source
at all serves as its geographic reference data (loaded by
``refresh --from-dataset``, seeded by ``app.cli.load_e2e_data``). This module is
the acceptance test of that load: the rows land in ``public.referentiel_*`` and
the SQL read path answers what the Playwright suite expects of them.

The HTTP contracts are pinned separately
(``tests/integration/controllers/test_referentiel.py``), on the
factory dataset; what is asserted here is the *dataset*: the parcels a site is
created from, the buildings discovered inside them, and the addresses their
suggestions return.
"""

from contextlib import asynccontextmanager
import json
from unittest.mock import patch

import pytest
from shapely.geometry import shape
from sqlalchemy import text

from app.schemas.referentiel import (
    RNB_IN_POLYGON_AREA_RATIO,
    RNBS_FOR_EMPRISE_LIMIT,
)
from app.services import referentiel_repository as repository
from app.services.referentiel import check_referentiel_ready
from app.services.referentiel_sample import (
    DATASET_PATH,
    materialize_dataset,
    open_connection,
    promote_shadow,
    read_dataset,
)

from tests.utils.api import build_api_url


#: The parcel the creation flow of the e2e starts from, and the one the second
#: scenario adds.
PARCELLE_KEY = "940800000C0051"
SECOND_PARCELLE_KEY = "940800000C0052"

#: The buildings inside that parcel (by the 25 % rule of ``rnbs_for_emprise``).
INSIDE_RNBS = ("6Z1RNJVX4CE7", "BM1TZPB6YQFZ", "EKC1W4JJJBV8")

#: The building of the second parcel, whose address is the "Rue Rabelais" one.
RABELAIS_RNB = "AA1TEST000001"
RABELAIS_KEY = "94080_6030_00010"
MIRABEAU_KEY = "94080_6160_00035"

MERGED_TABLES = (
    "public.referentiel_rnb",
    "public.referentiel_adresse",
    "public.referentiel_parcelle",
)


@pytest.fixture
def dataset_url(test_db_session_scope) -> str:
    """This worker's database, as the sample commands take it."""
    return test_db_session_scope.sync_url


@pytest.fixture
def dataset_tables(dataset_url):
    """Load the committed dataset into ``public.referentiel_*``, then empty it.

    Function-scoped, and named first by every test that needs it: the promotion
    drops and recreates the merged tables, so it has to run before any session
    holds a lock on them. The teardown puts them back the way the rest of the
    suite expects them — empty — whatever the test did.
    """
    with open_connection(dataset_url) as conn:
        counts = materialize_dataset(conn, read_dataset(DATASET_PATH))
        loaded = promote_shadow(conn)
    assert loaded == counts
    yield counts
    with open_connection(dataset_url) as conn:
        conn.execute("DROP SCHEMA IF EXISTS referentiel_sample CASCADE")
        conn.execute(f"TRUNCATE {', '.join(MERGED_TABLES)}")
        conn.commit()


@pytest.fixture
def probe_session(integration_db_session):
    """Give the startup probe the session of the test.

    In production the probe opens a short-lived session through
    ``session_scope``; a test process has no application factory, so the guard
    is handed the session that already points at this worker's database.
    """

    @asynccontextmanager
    async def own_scope(factory=None):
        yield integration_db_session

    with patch("app.services.referentiel.session_scope", own_scope):
        yield integration_db_session


class TestLoader:
    async def test_it_writes_the_three_tables(self, dataset_tables, integration_engine):
        """GIVEN the committed dataset
        WHEN it is materialised into the merged tables
        THEN each table holds its rows, with the SRID and the types of the
        columns the queries expect."""
        # the loader copies the file: what it wrote is what was read. Which
        # rows the file holds is the contract test's business
        assert read_dataset(DATASET_PATH).keys() == dataset_tables.keys()
        assert all(count > 0 for count in dataset_tables.values())

        async with integration_engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT ST_SRID(emprise), ST_GeometryType(emprise),"
                        "       hauteur, cle_interop_ban"
                        "  FROM public.referentiel_rnb"
                        " WHERE rnb_id = 'BM1TZPB6YQFZ'"
                    )
                )
            ).one()

        assert row[0] == 4326
        assert row[1] == "ST_MultiPolygon"
        assert row[2] == 1200
        assert row[3] == [MIRABEAU_KEY]

    async def test_the_tables_are_what_a_process_needs_to_boot(
        self, dataset_tables, probe_session
    ):
        """The startup probe reads the three tables without a specific row:
        a loaded dataset passes it."""
        await check_referentiel_ready()

    async def test_the_probe_refuses_empty_tables(self, probe_session):
        """GIVEN empty merged tables (the state the migration leaves)
        WHEN a process starts
        THEN it is refused, naming what is missing."""
        with pytest.raises(RuntimeError, match="referentiel_rnb"):
            await check_referentiel_ready()


class TestLoaderOnHandEditedRows:
    """The traps the committed file hides: a hand-edit is what the checks are for.

    Every footprint of ``dataset.json`` is a ``MultiPolygon``, every address has
    a position, so the ``ST_Multi``, the ``jsonb_typeof`` guards and the NULL
    columns are never reached by loading it. This dataset reaches them.
    """

    async def test_a_polygon_footprint_and_its_absences(self, dataset_url, tmp_path):
        """GIVEN a dataset holding a single ``Polygon``, a parcel and a building
        without a footprint, and an address without a position
        WHEN it is materialised
        THEN the polygon becomes the column's ``MULTIPOLYGON``, the missing
        footprints stay NULL, and the address keeps its row."""
        dataset = {
            "rnb": {
                "RNBPOLYGON001": {
                    "rnb_id": "RNBPOLYGON001",
                    "position": {"type": "Point", "coordinates": [2.4360, 48.8520]},
                    # one Polygon, not the MultiPolygon the column declares
                    "emprise": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [2.4360, 48.8520],
                                [2.4362, 48.8520],
                                [2.4362, 48.8522],
                                [2.4360, 48.8520],
                            ]
                        ],
                    },
                    "cle_interop_ban": [],
                    "hauteur": None,
                },
                "RNBFOOTLESS01": {
                    "rnb_id": "RNBFOOTLESS01",
                    "position": {"type": "Point", "coordinates": [2.4363, 48.8523]},
                    "emprise": None,
                    "cle_interop_ban": [],
                    "hauteur": 800,
                },
            },
            "adresses": {
                "94080_0000_90001": {
                    "cle_interop_ban": "94080_0000_90001",
                    "numero": 1,
                    "rep": None,
                    "nom_voie": "Rue sans position",
                    "code_postal": "94300",
                    "code_insee": "94080",
                    "nom_commune": "Vincennes",
                    "position": None,
                }
            },
            "parcelles": {
                "940800000Z9001": {
                    "reference_cadastrale": "940800000Z9001",
                    "emprise": None,
                }
            },
        }
        path = tmp_path / "dataset.json"
        path.write_text(json.dumps(dataset), encoding="utf-8")

        with open_connection(dataset_url) as conn:
            materialize_dataset(conn, read_dataset(path), schema="referentiel_edited")
            conn.commit()
            geometry = conn.execute(
                "SELECT ST_GeometryType(emprise), ST_SRID(emprise),"
                "       ST_NPoints(emprise)"
                "  FROM referentiel_edited.rnb WHERE rnb_id = 'RNBPOLYGON001'"
            ).fetchone()
            footless = conn.execute(
                "SELECT emprise IS NULL FROM referentiel_edited.rnb"
                " WHERE rnb_id = 'RNBFOOTLESS01'"
            ).fetchone()[0]
            address = conn.execute(
                "SELECT position IS NULL FROM referentiel_edited.adresse"
                " WHERE cle_interop_ban = '94080_0000_90001'"
            ).fetchone()[0]
            parcel = conn.execute(
                "SELECT emprise IS NULL FROM referentiel_edited.parcelle"
                " WHERE reference_cadastrale = '940800000Z9001'"
            ).fetchone()[0]
            conn.execute("DROP SCHEMA referentiel_edited CASCADE")
            conn.commit()

        assert geometry[0] == "ST_MultiPolygon"
        assert geometry[1] == 4326
        # the ring as it was written, closing point included
        assert geometry[2] == 4
        assert footless is True
        assert address is True
        assert parcel is True


class TestParcels:
    async def test_the_three_references_resolve(
        self, dataset_tables, integration_db_session
    ):
        """``POST /sites`` resolves the parcelles of the payload into an emprise:
        all three references of the e2e have one."""
        rows = await repository.fetch_parcelle_rows(
            integration_db_session,
            ["940800000C0051", "940800000C0052", "940800000E0135"],
        )

        assert sorted(row["reference_cadastrale"] for row in rows) == [
            "940800000C0051",
            "940800000C0052",
            "940800000E0135",
        ]
        assert all(row["emprise"] is not None for row in rows)


class TestBuildings:
    async def test_the_parcel_discovers_its_buildings(
        self, dataset_tables, integration_db_session
    ):
        """GIVEN the emprise of the first parcel of the e2e
        WHEN the buildings are discovered with the 25 % rule
        THEN the three buildings the front groups into buildings are returned,
        and none of another parcel."""
        emprise = read_dataset(DATASET_PATH)["parcelle"][PARCELLE_KEY]["emprise"]
        rows = await repository.fetch_rnbs_for_emprise_rows(
            integration_db_session,
            shape(emprise),
            RNB_IN_POLYGON_AREA_RATIO,
            RNBS_FOR_EMPRISE_LIMIT,
        )

        assert sorted(row["rnb_id"] for row in rows) == sorted(INSIDE_RNBS)
        # every row carries the address key the suggestions are built from
        assert {tuple(row["cle_interop_ban"]) for row in rows} == {(MIRABEAU_KEY,)}

    async def test_the_buildings_of_the_second_parcel_bring_rabelais(
        self, dataset_tables, integration_db_session
    ):
        """The second parcel of the creation flow is what makes the "Rue
        Rabelais" address appear next to the first one."""
        dataset = read_dataset(DATASET_PATH)
        rows = await repository.fetch_rnbs_for_emprise_rows(
            integration_db_session,
            shape(dataset["parcelle"][SECOND_PARCELLE_KEY]["emprise"]),
            RNB_IN_POLYGON_AREA_RATIO,
            RNBS_FOR_EMPRISE_LIMIT,
        )

        assert RABELAIS_RNB not in {row["rnb_id"] for row in rows}
        linked = await repository.fetch_linked_address_rows(
            integration_db_session,
            [RABELAIS_RNB],
            shape(dataset["parcelle"][SECOND_PARCELLE_KEY]["emprise"]),
        )

        assert [row["cle_interop_ban"] for row in linked] == [RABELAIS_KEY]


class TestAddresses:
    async def test_the_two_streets_of_the_suggestions_exist(
        self, dataset_tables, integration_db_session
    ):
        """GIVEN the address keys the buildings carry
        WHEN they are fetched as the suggestion service does
        THEN both streets are there, with the number the assertion filters on."""
        rows = await repository.fetch_adresse_rows(
            integration_db_session, [MIRABEAU_KEY, RABELAIS_KEY]
        )
        by_key = {row["cle_interop_ban"]: row for row in rows}

        assert (by_key[MIRABEAU_KEY]["numero"], by_key[MIRABEAU_KEY]["nom_voie"]) == (
            35,
            "Rue Mirabeau",
        )
        assert (by_key[RABELAIS_KEY]["numero"], by_key[RABELAIS_KEY]["nom_voie"]) == (
            10,
            "Rue Rabelais",
        )


class TestSuggestionsEndpoint:
    """The one HTTP call the e2e makes without mocking it."""

    async def test_the_rabelais_address_is_suggested(
        self,
        dataset_tables,
        authenticated_async_client,
    ):
        """GIVEN the dataset loaded and a building of the second parcel
        WHEN the suggestions of that building are asked for
        THEN the address the e2e asserts by text comes back, first tier."""
        response = await authenticated_async_client.get(
            build_api_url("referentiel/adresses/suggestions"),
            params={"rnbId": RABELAIS_RNB, "limit": 10},
        )

        assert response.status_code == 200, response.content
        items = response.json()["items"]
        suggested = [
            item for item in items if item["adresse"]["cleInteropBan"] == RABELAIS_KEY
        ]
        assert len(suggested) == 1
        assert suggested[0]["adresse"]["nomVoie"] == "Rue Rabelais"
        assert suggested[0]["adresse"]["numero"] == 10
        # the building the request names carries it: first tier, not proximity
        assert suggested[0]["type"] == "rattachee_rnb"
        assert suggested[0]["rnbId"] == RABELAIS_RNB
