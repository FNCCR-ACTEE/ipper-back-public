"""Integration tests of the referentiel sample pipeline.

Three things are pinned here:

- what the key export collects on a golden app database (the closure of the
  app data, plus the geography ranked by sites, by user rights, or clipped to a
  drawn GeoJSON area);
- what the builder selects on a full source — the closure *and* the areas,
  measured and capped (or, for a drawn area, measured and taken whole) — and
  what it therefore writes into the work schema;
- what the loader leaves in ``public.referentiel_*``: the canonical primary
  keys, indexes and column comments of the merged tables, so that a loaded
  environment keeps answering ``alembic check`` and the spatial queries.

The artifact round trip needs ``pg_dump``/``pg_restore``: it is skipped when
they are not installed or older than the server (the images and the CI ship the
PostgreSQL 18 client; ``IPPER_PG_DUMP``/``IPPER_PG_RESTORE`` point the tests at
another pair).

Every test that touches the merged tables puts them back to the migration
shape — empty — because the rest of the suite asserts they hold no row.
"""

from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace

from click.testing import CliRunner
from geoalchemy2.shape import from_shape
import pytest
from shapely.geometry import MultiPolygon, Polygon
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.referentiel_sample import refresh_command
from app.constants.geo import SRID_WGS_84
from app.fixtures.load import load_fixture
from app.models.referentiel.rnb import ReferentielRnb
import app.services.referentiel_sample as referentiel_sample_module
from app.services.referentiel_sample import (
    COMMUNE_AREA,
    DATASET_PATH,
    EMPRISE_AREA,
    GEOJSON_AREA,
    RANK_BY_GEOJSON,
    RANK_BY_OPS,
    WORK_SCHEMA,
    AreaRank,
    GeoJSONFilter,
    ReferentielSampleError,
    SampleKeys,
    build_sample,
    detect_source,
    export_keys,
    geojson_area,
    load_sample,
    materialize_dataset,
    materialize_fixtures,
    materialize_sample,
    open_connection,
    parse_geojson,
    plan_sample,
    promote_shadow,
    read_coverage,
    read_dataset,
    read_keys,
    verify_artifact,
    write_keys,
)

from tests.factory.adresse import AdresseFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.referentiel import (
    ADRESSE_KEY,
    ADRESSE_NEIGHBOUR_KEY,
    ADRESSE_WITHOUT_POSITION_KEY,
    PARCELLE_FAR_AWAY_KEY,
    PARCELLE_KEY,
    PARCELLE_WITHOUT_EMPRISE_KEY,
    RNB_KEY,
    RNB_STRADDLING_KEY,
    RNB_WITHOUT_EMPRISE_KEY,
    ReferentielAdresseFactory,
    ReferentielParcelleFactory,
    ReferentielRnbFactory,
    box_around,
    create_referentiel_sample,
)
from tests.factory.site import SiteFactory
from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory
from tests.integration.models.test_referentiel_tables import (
    _load_migration,
    _run_in_migration_context,
)


#: The two organismes publics of ``two_ops_with_a_site``.
VINCENNES_OP = "219400801"
PARIS_OP = "217500016"

#: The WGS84 polygon around the Saumur rows of the fixture dataset.
EMPRISE_WKT = (
    "MULTIPOLYGON(((-0.1085 47.2530, -0.1078 47.2530, -0.1078 47.2535,"
    " -0.1085 47.2535, -0.1085 47.2530)))"
)

#: What the committed app fixtures put in the app tables.
FIXTURE_ADRESSES = 9
FIXTURE_PARCELS = 7
FIXTURE_RNB_IDS = 2

#: The rows of the committed referentiel dataset. Which keys it holds is the
#: contract test's business (tests/unit/fixtures); what is asserted here is that
#: the loader copies every one of them.
DATASET_ROWS = {name: len(rows) for name, rows in read_dataset(DATASET_PATH).items()}

FIXTURE_FILES = (
    "organisme_public.yaml",
    "adresses.yaml",
    "sites.yaml",
    "site_parcelles.yaml",
    "batiments.yaml",
    "batiment_rnb.yaml",
)

MERGED_TABLES = (
    "public.referentiel_rnb",
    "public.referentiel_adresse",
    "public.referentiel_parcelle",
)


@pytest.fixture
def database_url(test_db_session_scope) -> str:
    """This worker's test database, as the settings expose it.

    The SQLAlchemy URL, driver included (``postgresql+psycopg://…``): the
    commands are the ones that strip it for psycopg and for ``pg_dump``, so
    handing them anything else would hide exactly the bug this shape catches.
    """
    return test_db_session_scope.sync_url


@pytest.fixture
def session_factory(integration_engine):
    """Sessions that commit: the builder reads from another connection."""
    return async_sessionmaker(
        bind=integration_engine, expire_on_commit=False, class_=AsyncSession
    )


@pytest.fixture
async def app_fixtures(session_factory):
    """The committed app fixtures, committed in turn (sites, parcels, RNB ids)."""
    async with session_factory() as session:
        for fixture in FIXTURE_FILES:
            await load_fixture(session, fixture)
    yield
    async with session_factory() as session:
        for table in (
            "batiment_rnb",
            "batiment",
            "site_parcelle",
            "site",
            "adresse",
            "organisme_public",
        ):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()


async def clean_referentiel_tables(session_factory) -> None:
    """Leave the merged tables empty and the work schema gone.

    A loaded sample replaces ``public.referentiel_*`` with tables of the same
    shape, so truncating them is enough to give the rest of the suite — which
    asserts they are empty — the database it expects.
    """
    async with session_factory() as session:
        await session.execute(text(f"DROP SCHEMA IF EXISTS {WORK_SCHEMA} CASCADE"))
        await session.execute(text(f"TRUNCATE {', '.join(MERGED_TABLES)}"))
        await session.commit()


@pytest.fixture
async def clean_referentiel_dataset(session_factory):
    """Put the merged tables back to the shape and the emptiness of the migration."""
    yield
    await clean_referentiel_tables(session_factory)


@pytest.fixture
async def referentiel_dataset(session_factory, clean_referentiel_dataset):
    """The 12 rows of ``tests/factory/referentiel.py``, committed."""
    async with session_factory() as session:
        sample = await create_referentiel_sample(session)
        await session.commit()
    return sample


@pytest.fixture
async def merged_counts(integration_engine):
    """Row counts of the three merged tables, read on a fresh connection."""

    async def _counts() -> dict[str, int]:
        async with integration_engine.connect() as conn:
            return {
                table: (
                    await conn.execute(text(f"SELECT count(*) FROM {table}"))
                ).scalar_one()
                for table in MERGED_TABLES
            }

    return _counts


@pytest.fixture
async def app_rows(session_factory):
    """Delete the application rows a test created, in foreign-key order.

    The ranking reads the golden database through second connections, so the
    rows have to be committed, and therefore deleted explicitly: they carry
    fixed SIRENs, and a leak would make the next test read them.
    """
    yield
    async with session_factory() as session:
        for table in ("user_op_role", "users", "site", "adresse", "organisme_public"):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()


@pytest.fixture
async def two_ops_with_a_site(session_factory, clean_referentiel_dataset, app_rows):
    """Two organismes publics, one site each, in two communes far apart.

    The golden database the ops ranking reads: ``VINCENNES_OP`` in Saumur,
    ``PARIS_OP`` in Paris, both with one located site.
    """
    async with session_factory() as session:
        ops = {}
        for op_id, nom, cle, code, nom_commune, point in (
            (
                VINCENNES_OP,
                "Vincennes",
                "49328_0000_00001",
                "49328",
                "Saumur",
                "POINT (-0.1082 47.2532)",
            ),
            (
                PARIS_OP,
                "Paris",
                "75056_0000_00001",
                "75056",
                "Paris",
                "POINT (2.3522 48.8566)",
            ),
        ):
            adresse = await AdresseFactory.create(
                session,
                cle_interop_ban=cle,
                code_insee=code,
                nom_commune=nom_commune,
                position=point,
            )
            ops[op_id] = await OrganismePublicFactory.create(session, id=op_id, nom=nom)
            await SiteFactory.create(session, op=ops[op_id], adresse_principale=adresse)
        await session.commit()
    return ops


@pytest.fixture
async def two_distant_communes(session_factory, clean_referentiel_dataset):
    """Two communes far apart, one parcel and one building in each.

    Plus a parcel and a building *between* them, in the bounding box of the two
    communes but in neither: the regression dataset of the cap, because a
    materialisation that compares a geometry with ``&&`` against a *collection*
    of commune boxes would take them too (a collection's box is the box of all
    of them).
    """
    async with session_factory() as session:
        await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban="49328_0000_00001",
            code_insee="49328",
            nom_commune="Saumur",
            position="POINT (-0.1082 47.2532)",
        )
        await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban="75056_0000_00001",
            code_insee="75056",
            nom_commune="Paris",
            position="POINT (2.3522 48.8566)",
        )
        for reference, centre in (
            ("49328000AA0001", (-0.1082, 47.2532)),
            ("75056000AA0001", (2.3522, 48.8566)),
        ):
            await ReferentielParcelleFactory.create(
                session,
                reference_cadastrale=reference,
                emprise=box_around(*centre),
            )
            await ReferentielRnbFactory.create(
                session,
                rnb_id=f"RNB{reference}",
                emprise=box_around(*centre),
                position=f"POINT ({centre[0]} {centre[1]})",
            )
        # between Saumur and Paris, in the bounding box of both, in neither
        await ReferentielParcelleFactory.create(
            session,
            reference_cadastrale="99999000AA0001",
            emprise=box_around(1.0, 48.0),
        )
        await ReferentielRnbFactory.create(
            session,
            rnb_id="RNBBETWEEN",
            emprise=box_around(1.0, 48.0),
            position="POINT (1.0 48.0)",
        )


@pytest.fixture
async def legacy_source(
    integration_engine, referentiel_dataset, clean_referentiel_dataset
):
    """Move the dataset into a ``referentiel`` schema, as the data team ships it.

    The merged tables are dropped, so ``detect_source`` has to fall back to the
    shape a delivery from the data team has.
    """
    async with integration_engine.begin() as conn:
        await conn.execute(text("CREATE SCHEMA referentiel"))
        for name in ("rnb", "adresse", "parcelle"):
            await conn.execute(
                text(
                    f"CREATE TABLE referentiel.{name} (LIKE public.referentiel_{name})"
                )
            )
            await conn.execute(
                text(
                    f"INSERT INTO referentiel.{name}"
                    f" SELECT * FROM public.referentiel_{name}"
                )
            )
        await conn.execute(text(f"DROP TABLE {', '.join(MERGED_TABLES)}"))
    yield
    async with integration_engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS referentiel CASCADE"))
        # the migration owns the shape of the merged tables: build them again
        await conn.run_sync(_run_in_migration_context, _load_migration().upgrade)


@pytest.fixture
def pg_tools(database_url):
    """A ``pg_dump``/``pg_restore`` pair able to talk to the test server."""
    dump = os.environ.get("IPPER_PG_DUMP") or shutil.which("pg_dump")
    restore = os.environ.get("IPPER_PG_RESTORE") or shutil.which("pg_restore")
    if not dump or not restore:
        pytest.skip("pg_dump and pg_restore are not installed")
    with open_connection(database_url) as conn:
        server_version = conn.execute("SHOW server_version").fetchone()[0]
    server_major = int(re.match(r"(\d+)", server_version).group(1))
    client = subprocess.run(
        [dump, "--version"], check=True, capture_output=True, text=True
    ).stdout
    client_major = int(re.search(r"\(PostgreSQL\) (\d+)", client).group(1))
    if client_major < server_major:
        pytest.skip(
            f"pg_dump {client_major} cannot dump a server {server_major}:"
            " point IPPER_PG_DUMP/IPPER_PG_RESTORE at a newer client"
        )
    return dump, restore


def _refresh(*arguments: str):
    """Run the one command, with its arguments spelled out by the test."""
    return CliRunner().invoke(refresh_command, list(arguments))


def _artefact_arguments(pg_tools, output: Path) -> list[str]:
    """``--output`` plus the ``pg_dump``/``pg_restore`` pair of the test server."""
    pg_dump, pg_restore = pg_tools
    return [
        "--output",
        str(output),
        "--pg-dump",
        pg_dump,
        "--pg-restore",
        pg_restore,
    ]


def _square_geometry(west: float, south: float, east: float, north: float) -> dict:
    """A WGS84 square, as a GeoJSON ``Polygon``: half a degree, no more."""
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [west, south],
                [east, south],
                [east, north],
                [west, north],
                [west, south],
            ]
        ],
    }


#: Two squares around Saumur and Paris, shipped as one filter. Their *box*
#: spans both communes and everything between them; the shape does not, which
#: is the whole point of taking a drawn area for its shape.
GEOJSON_TWO_SQUARES = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {"nom": "Saumur"},
            "geometry": _square_geometry(-0.12, 47.24, -0.09, 47.27),
        },
        {
            "type": "Feature",
            "properties": {"nom": "Paris"},
            "geometry": _square_geometry(2.34, 48.84, 2.37, 48.87),
        },
    ],
}

#: The ``AREA`` polygon of ``tests/factory/referentiel.py``, as an operator
#: would export it: it covers the sample, its straddling building included.
GEOJSON_AREA_SQUARE = _square_geometry(-0.1085, 47.2530, -0.1078, 47.2535)


def _geojson_filter(
    payload: dict | None = None, label: str = "two-squares.geojson"
) -> GeoJSONFilter:
    return parse_geojson(
        GEOJSON_TWO_SQUARES if payload is None else payload, label=label
    )


def _geojson_keys() -> SampleKeys:
    """The key set of a filter-only geography: no closure, one drawn area."""
    return SampleKeys(
        parcelle_references=(),
        rnb_ids=(),
        adresse_keys=(),
        areas=(geojson_area(_geojson_filter()),),
        generated_at="2026-11-10T08:00:00+00:00",
        database="test",
        rank_by=RANK_BY_GEOJSON,
    )


class TestSeveralCommunes:
    """The cap is per commune: what lies *between* them must stay out."""

    async def test_only_the_retained_communes_and_between_nothing(
        self, database_url, two_distant_communes
    ):
        """GIVEN two communes 400 km apart and a parcel and a building between
        them
        WHEN the sample is materialised
        THEN the artifact holds the two communes and not what their bounding
        box contains — a ``&&`` against a collection of boxes would take it."""
        keys = SampleKeys(
            parcelle_references=(),
            rnb_ids=(),
            adresse_keys=(),
            areas=(
                AreaRank(COMMUNE_AREA, "49328 Saumur", "49328", None, 2),
                AreaRank(COMMUNE_AREA, "75056 Paris", "75056", None, 2),
            ),
            generated_at="2026-11-10T08:00:00+00:00",
            database="test",
        )

        with open_connection(database_url) as conn:
            plan = plan_sample(conn, keys, detect_source(conn))
            counts = materialize_sample(conn, plan, detect_source(conn))
            between = conn.execute(
                "SELECT"
                " (SELECT count(*) FROM referentiel_sample.parcelle"
                "   WHERE reference_cadastrale = '99999000AA0001'),"
                " (SELECT count(*) FROM referentiel_sample.rnb"
                "   WHERE rnb_id = 'RNBBETWEEN')"
            ).fetchone()

        assert [area.rank.code_insee for area in plan.selection.areas] == [
            "49328",
            "75056",
        ]
        assert counts == {"rnb": 2, "adresse": 2, "parcelle": 2}
        assert between == (0, 0)


class TestGeoJSONGeography:
    """The drawn filter: the shape it was drawn with, and no cap at all."""

    async def test_only_what_the_polygon_covers_is_taken(
        self, database_url, two_distant_communes
    ):
        """GIVEN two communes 400 km apart, as one two-part filter, and a parcel
        and a building between them
        WHEN the sample is materialised
        THEN the artifact holds the two communes and nothing of the box that
        spans them — the shape is what selects, not the envelope."""
        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            plan = plan_sample(conn, _geojson_keys(), layout)
            counts = materialize_sample(conn, plan, layout)
            between = conn.execute(
                "SELECT"
                " (SELECT count(*) FROM referentiel_sample.parcelle"
                "   WHERE reference_cadastrale = '99999000AA0001'),"
                " (SELECT count(*) FROM referentiel_sample.rnb"
                "   WHERE rnb_id = 'RNBBETWEEN')"
            ).fetchone()

        assert [area.rank.kind for area in plan.selection.areas] == [GEOJSON_AREA]
        assert counts == {"rnb": 2, "adresse": 2, "parcelle": 2}
        assert between == (0, 0)

    async def test_the_cap_does_not_apply(self, database_url, two_distant_communes):
        """GIVEN a drawn area and a 1-byte cap
        WHEN the plan is made
        THEN the area is still taken whole: the third approach is defined as
        uncapped, and says so in the plan and in coverage.json."""
        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            plan = plan_sample(conn, _geojson_keys(), layout, cap_bytes=1)
            counts = materialize_sample(conn, plan, layout)

        assert plan.cap_bytes is None
        assert plan.selection.first_excluded is None
        assert plan.selection.size_bytes > 1
        assert counts == {"rnb": 2, "adresse": 2, "parcelle": 2}

    async def test_the_measurement_is_the_selection(
        self, database_url, two_distant_communes
    ):
        """The area is measured with the predicate it is selected with, so the
        size published in coverage.json is what was added, not a box's upper
        bound."""
        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            plan = plan_sample(conn, _geojson_keys(), layout)
            counts = materialize_sample(conn, plan, layout)

        measured = plan.selection.areas[0].tables

        assert {name: footprint.rows for name, footprint in measured.items()} == counts

    async def test_a_building_straddling_the_edge_is_taken(
        self, database_url, referentiel_dataset
    ):
        """A footprint that overlaps the polygon is inside it: the building on
        the boundary is the one a user clicks on from either side. A row whose
        geometry is NULL never matches — a footprint-less building is still
        taken by its position, an address with no position is not."""
        keys = SampleKeys(
            parcelle_references=(),
            rnb_ids=(),
            adresse_keys=(),
            areas=(
                geojson_area(
                    _geojson_filter(GEOJSON_AREA_SQUARE, label="area.geojson")
                ),
            ),
            generated_at="2026-11-10T08:00:00+00:00",
            database="test",
            rank_by=RANK_BY_GEOJSON,
        )

        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            counts = materialize_sample(conn, plan_sample(conn, keys, layout), layout)
            kept_rnb = {
                row[0]
                for row in conn.execute("SELECT rnb_id FROM referentiel_sample.rnb")
            }
            kept_parcelle = {
                row[0]
                for row in conn.execute(
                    "SELECT reference_cadastrale FROM referentiel_sample.parcelle"
                )
            }
            kept_adresse = {
                row[0]
                for row in conn.execute(
                    "SELECT cle_interop_ban FROM referentiel_sample.adresse"
                )
            }

        assert counts == {"rnb": 4, "adresse": 4, "parcelle": 1}
        assert RNB_STRADDLING_KEY in kept_rnb
        # no footprint: selected by the position of its building
        assert RNB_WITHOUT_EMPRISE_KEY in kept_rnb
        assert kept_parcelle == {PARCELLE_KEY}
        # no position, and not in the closure: a spatial predicate cannot match
        # a NULL point, and that is the intent
        assert ADRESSE_WITHOUT_POSITION_KEY not in kept_adresse

    async def test_a_polygon_that_covers_nothing_is_refused(
        self, database_url, referentiel_dataset
    ):
        """GIVEN a polygon somewhere else entirely — the classic swapped
        latitude/longitude passes every range check
        WHEN the sample is planned
        THEN it is an error, not a closure-only artifact: the load would replace
        a good geography with it, and nothing would say so."""
        elsewhere = geojson_area(
            _geojson_filter(
                _square_geometry(47.25, -0.11, 47.26, -0.10),  # lat, lon: swapped
                label="swapped.geojson",
            )
        )
        keys = replace(_geojson_keys(), areas=(elsewhere,))

        with open_connection(database_url) as conn:
            with pytest.raises(ReferentielSampleError, match="covers no parcel"):
                plan_sample(conn, keys, detect_source(conn))

    async def test_the_export_turns_the_filter_into_the_geography(
        self, database_url, two_ops_with_a_site
    ):
        """GIVEN a filter
        WHEN the keys are exported
        THEN the geography is one drawn area, carrying its polygon — and the
        closure is read as it always was."""
        with open_connection(database_url) as conn:
            keys = export_keys(
                conn,
                database="test",
                geojson=_geojson_filter(),
            )

        assert keys.rank_by == RANK_BY_GEOJSON
        assert keys.ops == ()
        assert [area.kind for area in keys.areas] == [GEOJSON_AREA]
        assert keys.areas[0].geometry == _geojson_filter().geometry
        assert keys.areas[0].bbox == _geojson_filter().bbox
        assert len(keys.adresse_keys) == 2

    async def test_a_filter_refuses_an_op_list(self, database_url, two_ops_with_a_site):
        """A filter is the whole geography: an OP list asked for on top of it
        would be silently dropped, so it is refused."""
        with open_connection(database_url) as conn:
            with pytest.raises(ReferentielSampleError, match="does not go with"):
                export_keys(
                    conn,
                    database="test",
                    geojson=_geojson_filter(),
                    ops=(VINCENNES_OP,),
                )

    async def test_the_geojson_ranking_needs_a_filter(
        self, database_url, two_ops_with_a_site
    ):
        """GIVEN the geojson ranking and no filter
        WHEN the keys are exported
        THEN it refuses instead of building an ops geography the ranking does
        not describe."""
        with open_connection(database_url) as conn:
            with pytest.raises(
                ReferentielSampleError, match="takes its polygon from a filter"
            ):
                export_keys(conn, database="test", rank_by=RANK_BY_GEOJSON)


class TestFactoryDataset:
    async def test_it_covers_the_edge_cases_the_queries_care_about(
        self, referentiel_dataset
    ):
        sample = referentiel_dataset

        # the label predicate is about the number and the street: the address
        # without either is not a suggestion, while the one without a position
        # is labelled but out of reach of the radius query
        assert sample.displayable_address_keys == tuple(
            sorted((ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY, ADRESSE_WITHOUT_POSITION_KEY))
        )
        assert len(sample.adresses) == 5
        assert len(sample.rnbs) == 4
        assert len(sample.parcelles) == 3
        # a building without footprint, a building without address, a parcel
        # without outline: the rows that make the spatial queries interesting
        assert sample.rnbs[RNB_WITHOUT_EMPRISE_KEY].emprise is None
        assert sample.rnbs[RNB_WITHOUT_EMPRISE_KEY].cle_interop_ban
        assert sample.parcelles[PARCELLE_WITHOUT_EMPRISE_KEY].emprise is None


class TestExportKeys:
    async def test_collects_the_closure_and_the_geography(
        self, database_url, app_fixtures
    ):
        """GIVEN the committed fixtures
        WHEN the keys of one OP are exported
        THEN the parcels, buildings and addresses the app references are in,
        with the communes of that OP's sites as the geography."""
        with open_connection(database_url) as conn:
            keys = export_keys(conn, database="test", ops=(VINCENNES_OP,))
            communes = conn.execute(
                """
                SELECT a.code_insee, count(*)
                FROM site s JOIN adresse a ON a.cle_interop_ban = s.adresse_principale_id
                WHERE s.op_id = %s
                GROUP BY 1 ORDER BY 2 DESC, 1
                """,
                (VINCENNES_OP,),
            ).fetchall()

        assert len(keys.parcelle_references) == FIXTURE_PARCELS
        assert len(keys.rnb_ids) == FIXTURE_RNB_IDS
        assert len(keys.adresse_keys) == FIXTURE_ADRESSES
        # sorted on output: two exports of the same database are identical
        assert keys.parcelle_references == tuple(sorted(keys.parcelle_references))
        assert [(area.code_insee, area.sites) for area in keys.areas] == [
            (code_insee, sites) for code_insee, sites in communes
        ]
        assert keys.areas[0].label == "94080 Vincennes"
        assert keys.areas[0].kind == COMMUNE_AREA
        assert keys.rank_by == RANK_BY_OPS


async def _right(session, op, *, active: bool = True) -> None:
    """Give one more user a role on ``op``."""
    user = await UserFactory.create(session, is_active=active)
    await UserRoleFactory.create(session, organisme_public=op, user=user)


class TestOpsRanking:
    """The geography follows the users, not the biggest cities."""

    async def _rights(self, session, op, *, active: bool = True, times: int = 1):
        """Give ``times`` distinct users a role on ``op``."""
        for _ in range(times):
            await _right(session, op, active=active)

    async def test_the_ops_with_the_most_user_rights_come_first(
        self, database_url, two_ops_with_a_site, session_factory
    ):
        """GIVEN Vincennes carried by two active users and Paris by one
        WHEN the keys are exported with the ops ranking
        THEN the communes of Vincennes come before the ones of Paris."""
        async with session_factory() as session:
            await self._rights(session, two_ops_with_a_site[VINCENNES_OP], times=2)
            await self._rights(session, two_ops_with_a_site[PARIS_OP])

        with open_connection(database_url) as conn:
            keys = export_keys(conn, database="test", rank_by=RANK_BY_OPS)

        assert [(area.code_insee, area.users) for area in keys.areas] == [
            ("49328", 2),
            ("75056", 1),
        ]
        assert keys.rank_by == RANK_BY_OPS
        assert keys.areas[0].op_id == VINCENNES_OP
        assert keys.areas[0].kind == COMMUNE_AREA

    async def test_a_right_of_an_inactive_user_does_not_count(
        self, database_url, two_ops_with_a_site, session_factory
    ):
        """WHEN one OP is carried by an active user and the other by a
        deactivated one
        THEN the deactivated one is not a user of the application, and its OP
        is not in the ranking at all."""
        async with session_factory() as session:
            await self._rights(session, two_ops_with_a_site[VINCENNES_OP])
            await self._rights(session, two_ops_with_a_site[PARIS_OP], active=False)

        with open_connection(database_url) as conn:
            keys = export_keys(conn, database="test", rank_by=RANK_BY_OPS)

        assert [(area.code_insee, area.users) for area in keys.areas] == [
            ("49328", 1),
        ]
        assert keys.areas[0].op_id == VINCENNES_OP

    async def test_the_list_of_ops_replaces_the_ranking(
        self, database_url, two_ops_with_a_site, session_factory
    ):
        """GIVEN a ranking that would put Vincennes first
        WHEN the OPs are named in the other order
        THEN that order is the one taken."""
        async with session_factory() as session:
            await self._rights(session, two_ops_with_a_site[VINCENNES_OP], times=3)

        with open_connection(database_url) as conn:
            keys = export_keys(
                conn,
                database="test",
                rank_by=RANK_BY_OPS,
                ops=(PARIS_OP, VINCENNES_OP),
            )

        assert [area.code_insee for area in keys.areas] == ["75056", "49328"]
        assert keys.ops == (PARIS_OP, VINCENNES_OP)
        assert keys.areas[1].users == 3

    async def test_an_unknown_siren_is_refused(self, database_url, two_ops_with_a_site):
        """An explicit list is a reproduction: a typo must not ship a smaller
        sample silently."""
        with (
            open_connection(database_url) as conn,
            pytest.raises(ReferentielSampleError, match="999999999"),
        ):
            export_keys(
                conn,
                database="test",
                rank_by=RANK_BY_OPS,
                ops=(VINCENNES_OP, "999999999"),
            )

    async def test_a_commune_shared_by_two_ops_is_one_area(
        self, database_url, two_ops_with_a_site, session_factory
    ):
        """GIVEN a second OP that also has a site in the first OP's commune
        WHEN the keys are exported
        THEN that commune is one area, at the rank of the first OP, with both
        sites counted and the rights of the first one."""
        async with session_factory() as session:
            await self._rights(session, two_ops_with_a_site[VINCENNES_OP], times=2)
            await self._rights(session, two_ops_with_a_site[PARIS_OP])
            paris = two_ops_with_a_site[PARIS_OP]
            adresse = await AdresseFactory.create(
                session,
                cle_interop_ban="49328_0000_00009",
                code_insee="49328",
                nom_commune="Saumur",
                position="POINT (-0.1081 47.2531)",
            )
            await SiteFactory.create(session, op=paris, adresse_principale=adresse)

        with open_connection(database_url) as conn:
            keys = export_keys(conn, database="test", rank_by=RANK_BY_OPS)

        assert [area.code_insee for area in keys.areas] == ["49328", "75056"]
        assert keys.areas[0].sites == 2
        assert keys.areas[0].users == 2
        assert keys.areas[1].op_id == PARIS_OP

    async def test_without_any_right_the_geography_is_refused(
        self, database_url, two_ops_with_a_site
    ):
        """GIVEN a golden database with no right at all (a fresh environment)
        WHEN the keys are exported
        THEN it refuses rather than shipping the closure alone: the message says
        what to give instead."""
        with open_connection(database_url) as conn:
            with pytest.raises(
                ReferentielSampleError, match="nowhere to take the geography"
            ) as error:
                export_keys(conn, database="test")

        assert "--op" in str(error.value)
        assert "--geojson" in str(error.value)
        assert "--from-fixtures" in str(error.value)


class TestEmpriseAreas:
    """An organisme public is taken through its emprise when it has one."""

    async def _op_with_emprise(self, session, op_id: str, nom: str):
        return await OrganismePublicFactory.create(
            session,
            id=op_id,
            nom=nom,
            emprise=from_shape(self._polygon(), srid=SRID_WGS_84),
        )

    @staticmethod
    def _polygon() -> MultiPolygon:
        """The ~50 x 55 m area the Saumur rows of the dataset sit in."""
        return MultiPolygon(
            [
                Polygon(
                    [
                        (-0.1085, 47.2530),
                        (-0.1078, 47.2530),
                        (-0.1078, 47.2535),
                        (-0.1085, 47.2535),
                        (-0.1085, 47.2530),
                    ]
                )
            ]
        )

    async def _give_emprise(self, session, op_id: str) -> None:
        """Give an OP that already exists the polygon above."""
        await session.execute(
            text(
                "UPDATE organisme_public SET emprise = ST_GeomFromText(:wkt, 4326)"
                " WHERE id = :op_id"
            ),
            {"wkt": EMPRISE_WKT, "op_id": op_id},
        )
        await session.commit()

    async def test_an_emprise_is_taken_whole_addresses_included(
        self, database_url, referentiel_dataset, session_factory, app_rows
    ):
        """GIVEN an OP whose emprise covers the Saumur rows of the dataset
        WHEN the sample is planned and materialised
        THEN its addresses, parcels and buildings inside the emprise come
        along — the emprise carries no INSEE code, so they are taken
        spatially."""
        async with session_factory() as session:
            await self._op_with_emprise(session, VINCENNES_OP, "Vincennes")
            await session.commit()

        with open_connection(database_url) as conn:
            keys = export_keys(
                conn, database="test", rank_by=RANK_BY_OPS, ops=(VINCENNES_OP,)
            )
            layout = detect_source(conn)
            plan = plan_sample(conn, keys, layout)
            counts = materialize_sample(conn, plan, layout)

        area = plan.selection.areas[0]
        assert area.rank.kind == EMPRISE_AREA
        assert area.rank.op_id == VINCENNES_OP
        assert counts == {"rnb": 4, "adresse": 4, "parcelle": 1}

    async def test_without_the_emprise_an_op_falls_back_to_its_communes(
        self, database_url, referentiel_dataset, two_ops_with_a_site, session_factory
    ):
        """GIVEN an OP that has both an emprise and a site
        WHEN the emprises are turned off
        THEN its own sites decide the geography — the emprise is what is taken
        by default, and the flag is what makes the fallback reachable."""
        async with session_factory() as session:
            await self._give_emprise(session, VINCENNES_OP)

        with open_connection(database_url) as conn:
            by_default = export_keys(
                conn, database="test", rank_by=RANK_BY_OPS, ops=(VINCENNES_OP,)
            )
            without = export_keys(
                conn,
                database="test",
                rank_by=RANK_BY_OPS,
                ops=(VINCENNES_OP,),
                op_emprise=False,
            )

        assert [area.kind for area in by_default.areas] == [EMPRISE_AREA]
        assert [area.kind for area in without.areas] == [COMMUNE_AREA]
        assert [area.code_insee for area in without.areas] == ["49328"]

    async def test_a_bbox_alone_is_enough_for_an_emprise(
        self, database_url, session_factory, app_rows
    ):
        """The data team may ship the box the front centres its map on without
        the polygon: that box is a viable geography on its own."""
        async with session_factory() as session:
            await OrganismePublicFactory.create(
                session,
                id=VINCENNES_OP,
                nom="Vincennes",
                bbox=[-0.1085, 47.2530, -0.1078, 47.2535],
            )
            await session.commit()

        with open_connection(database_url) as conn:
            keys = export_keys(
                conn, database="test", rank_by=RANK_BY_OPS, ops=(VINCENNES_OP,)
            )

        assert [area.kind for area in keys.areas] == [EMPRISE_AREA]
        assert keys.areas[0].bbox == (-0.1085, 47.2530, -0.1078, 47.2535)

    async def test_an_op_with_neither_emprise_nor_site_is_skipped(
        self, database_url, two_ops_with_a_site, session_factory, app_rows
    ):
        """An OP the ranking chose with nothing to take would otherwise hold a
        slot under the cap for no row: it is reported and left out, and the
        ranked OPs that do have somewhere are still taken."""
        async with session_factory() as session:
            empty = await OrganismePublicFactory.create(
                session, id="219200466", nom="Malakoff"
            )
            await session.execute(
                text("DELETE FROM site WHERE op_id = :op_id"), {"op_id": "217500016"}
            )
            for _ in range(3):
                user = await UserFactory.create(session, is_active=True)
                await UserRoleFactory.create(session, organisme_public=empty, user=user)
            # the OP that does have a site, one step behind in the ranking
            await _right(session, two_ops_with_a_site[VINCENNES_OP])
            await session.commit()
        messages = []

        with open_connection(database_url) as conn:
            keys = export_keys(
                conn,
                database="test",
                rank_by=RANK_BY_OPS,
                on_progress=messages.append,
            )

        # the best-ranked OP has nowhere to take, so the next one is taken
        assert [area.code_insee for area in keys.areas] == ["49328"]
        assert keys.rank_by == RANK_BY_OPS
        assert any("no emprise and no site" in message for message in messages)

    async def test_an_explicit_list_that_yields_nothing_is_refused(
        self, database_url, session_factory, app_rows
    ):
        """An explicit list is a reproduction: when none of the named OPs has
        anywhere to take, it is an error rather than another geography."""
        async with session_factory() as session:
            await OrganismePublicFactory.create(
                session, id=VINCENNES_OP, nom="Vincennes"
            )
            await session.commit()

        with (
            open_connection(database_url) as conn,
            pytest.raises(ReferentielSampleError, match="no area to take"),
        ):
            export_keys(
                conn,
                database="test",
                rank_by=RANK_BY_OPS,
                ops=(VINCENNES_OP,),
            )


class TestMixedGeography:
    """A sample can take a commune and an OP emprise at once."""

    async def test_a_commune_and_an_emprise_are_taken_together(
        self, database_url, referentiel_dataset, two_ops_with_a_site, session_factory
    ):
        """GIVEN one OP taken through its emprise (around Paris) and another
        through the commune of its site (Saumur)
        WHEN the sample is measured and materialised
        THEN the addresses of both are in: the commune by its INSEE code, the
        emprise spatially."""
        async with session_factory() as session:
            paris = await OrganismePublicFactory.create(
                session,
                id="219200466",
                nom="Paris",
                bbox=[2.3300, 48.8500, 2.3310, 48.8510],
            )
            await session.commit()
        keys = SampleKeys(
            parcelle_references=(PARCELLE_FAR_AWAY_KEY,),
            rnb_ids=(),
            adresse_keys=(),
            generated_at="2026-11-10T08:00:00+00:00",
            database="test",
            areas=(
                AreaRank(
                    kind=COMMUNE_AREA,
                    label="49328 Saumur",
                    code_insee="49328",
                    bbox=None,
                    sites=1,
                    op_id=VINCENNES_OP,
                ),
                AreaRank(
                    kind=EMPRISE_AREA,
                    label=f"{paris.id} Paris",
                    code_insee=None,
                    bbox=(2.3300, 48.8500, 2.3310, 48.8510),
                    sites=0,
                    users=1,
                    op_id="219200466",
                ),
            ),
        )

        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            plan = plan_sample(conn, keys, layout)
            counts = materialize_sample(conn, plan, layout)
            saumur = conn.execute(
                "SELECT count(*) FROM referentiel_sample.adresse"
                " WHERE code_insee = '49328'"
            ).fetchone()[0]
            far_away = conn.execute(
                "SELECT count(*) FROM referentiel_sample.parcelle"
                " WHERE reference_cadastrale = %s",
                (PARCELLE_FAR_AWAY_KEY,),
            ).fetchone()[0]

        assert [area.rank.kind for area in plan.selection.areas] == [
            COMMUNE_AREA,
            EMPRISE_AREA,
        ]
        # the Saumur addresses by code, the far-away parcel by its box and key
        assert counts["adresse"] == saumur > 0
        assert far_away == 1

    async def test_an_area_above_the_cap_leaves_the_closure_alone(
        self, database_url, referentiel_dataset, session_factory, app_rows
    ):
        """A single OP emprise can weigh more than the whole cap; the refresh
        says so rather than shipping a silently empty geography."""
        async with session_factory() as session:
            await OrganismePublicFactory.create(
                session,
                id=VINCENNES_OP,
                nom="Vincennes",
                bbox=[-0.2, 47.1, 0.0, 47.4],
            )
            await session.commit()
        keys = SampleKeys(
            parcelle_references=(PARCELLE_KEY,),
            rnb_ids=(),
            adresse_keys=(),
            generated_at="2026-11-10T08:00:00+00:00",
            database="test",
            areas=(
                AreaRank(
                    kind=EMPRISE_AREA,
                    label=f"{VINCENNES_OP} Vincennes",
                    code_insee=None,
                    bbox=(-0.2, 47.1, 0.0, 47.4),
                    sites=0,
                    users=1,
                    op_id=VINCENNES_OP,
                ),
            ),
        )
        messages = []

        with open_connection(database_url) as conn:
            plan = plan_sample(
                conn,
                keys,
                detect_source(conn),
                cap_bytes=1,
                on_progress=messages.append,
            )

        assert plan.selection.areas == ()
        assert plan.selection.first_excluded.rank.kind == EMPRISE_AREA
        assert plan.closure["parcelle"].rows == 1
        assert any("exceeds the cap" in message for message in messages)


class TestBuildSelection:
    """What the builder keeps: the closure, then the communes under the cap."""

    def _keys(self) -> SampleKeys:
        return SampleKeys(
            parcelle_references=(PARCELLE_KEY, PARCELLE_WITHOUT_EMPRISE_KEY),
            rnb_ids=(RNB_KEY, RNB_WITHOUT_EMPRISE_KEY),
            adresse_keys=(ADRESSE_KEY,),
            areas=(AreaRank(COMMUNE_AREA, "49328 Saumur", "49328", None, 2),),
            generated_at="2026-11-10T08:00:00+00:00",
            database="test",
        )

    def _plan(self, database_url, cap_bytes: int = 1024**3):
        with open_connection(database_url) as conn:
            layout = detect_source(conn)
            plan = plan_sample(conn, self._keys(), layout, cap_bytes=cap_bytes)
            counts = materialize_sample(conn, plan, layout)
        return layout, plan, counts

    async def test_detects_the_merged_layout_of_the_main_database(
        self, database_url, referentiel_dataset
    ):
        with open_connection(database_url) as conn:
            layout = detect_source(conn)

        assert layout.label == "merged"
        assert layout.rnb == ("public", "referentiel_rnb")

    async def test_the_closure_is_the_referenced_rows_and_their_addresses(
        self, database_url, referentiel_dataset
    ):
        """The address closure adds the addresses of the retained buildings, not
        only the app cache: a stale cache must not ship a building whose
        suggestions answer nothing."""
        layout, plan, _ = self._plan(database_url)

        assert layout.label == "merged"
        assert plan.closure["parcelle"].rows == 2
        assert plan.closure["rnb"].rows == 2
        # the cached key, the neighbour of the retained building, and the two
        # addresses of the retained building that has no footprint
        assert plan.closure["adresse"].rows == 4

    async def test_the_communes_are_measured_and_kept_under_the_cap(
        self, database_url, referentiel_dataset
    ):
        _, plan, _ = self._plan(database_url)

        assert [area.rank.code_insee for area in plan.selection.areas] == ["49328"]
        assert plan.selection.areas[0].bbox is not None
        assert plan.selection.size_bytes > 0
        assert plan.selection.first_excluded is None
        assert plan.total_bytes == plan.closure_bytes + plan.selection.size_bytes

    async def test_a_cap_below_the_first_commune_leaves_the_closure_alone(
        self, database_url, referentiel_dataset
    ):
        """The closure is a floor: a tiny cap only empties the geography."""
        _, plan, counts = self._plan(database_url, cap_bytes=1)

        assert plan.selection.areas == ()
        assert plan.selection.first_excluded.rank.code_insee == "49328"
        assert counts == {"rnb": 2, "adresse": 4, "parcelle": 2}

    async def test_materialization_is_the_closure_plus_the_commune_area(
        self, database_url, referentiel_dataset
    ):
        """WHEN the plan is materialised
        THEN the work schema holds the closure *and* the rows of the covered
        commune: the building that is only in its box, and every address of the
        commune — one of which the app never cached."""
        _, _, counts = self._plan(database_url)

        # 2 buildings of the closure, plus the one that has no address; the
        # parcel of the commune is already in the closure and the other has no
        # outline, so parcels do not grow. The buildings that only straddle the
        # query area of the factory (RNB_STRADDLING_KEY is there for the 50 %
        # ratio of the discovery query) stay out: the commune is the box of its
        # addresses, not of a hand-drawn polygon.
        assert counts == {"rnb": 3, "adresse": 5, "parcelle": 2}

    async def test_the_loader_owns_the_column_comments_of_the_merged_tables(
        self, database_url, referentiel_dataset
    ):
        """WHEN a sample built from these tables is promoted
        THEN the loaded tables carry exactly the table and column comments the
        models declare: the work tables carry none (``CREATE TABLE (LIKE …)``
        copies none), and a source comment is replaced by the model's, so the
        load cannot make ``alembic check`` drift."""
        with open_connection(database_url) as conn:
            conn.execute(
                "COMMENT ON COLUMN public.referentiel_rnb.rnb_id IS"
                " 'a comment of the source, unknown to the models'"
            )
            conn.commit()

        self._plan(database_url)

        with open_connection(database_url) as conn:
            promote_shadow(conn)
            comments = dict(
                conn.execute(
                    """
                    SELECT a.attname, col_description(a.attrelid, a.attnum)
                    FROM pg_attribute a
                    WHERE a.attrelid = 'public.referentiel_rnb'::regclass
                      AND a.attnum > 0 AND NOT a.attisdropped
                    """
                ).fetchall()
            )

            table_comment = conn.execute(
                "SELECT obj_description('public.referentiel_rnb'::regclass, 'pg_class')"
            ).fetchone()[0]

        model = ReferentielRnb.__table__
        assert comments["hauteur"] == "Hauteur du bâtiment, en centimètres."
        assert comments["rnb_id"] == model.columns["rnb_id"].comment
        assert table_comment == model.comment


class TestCommittedDataset:
    """The dataset committed with the code, promoted into the merged tables."""

    async def test_it_fills_the_merged_tables(
        self, database_url, clean_referentiel_dataset, merged_counts
    ):
        """GIVEN the committed dataset
        WHEN it is materialised and promoted
        THEN the three merged tables hold exactly its rows, and the work schema
        is gone."""
        with open_connection(database_url) as conn:
            counts = materialize_dataset(conn, read_dataset(DATASET_PATH))
            loaded = promote_shadow(conn)

        assert counts == DATASET_ROWS
        assert loaded == counts
        assert await merged_counts() == {
            f"public.referentiel_{name}": rows for name, rows in DATASET_ROWS.items()
        }

    async def test_the_dataset_goes_all_the_way_to_the_merged_tables(
        self,
        tmp_path: Path,
        database_url,
        clean_referentiel_dataset,
        merged_counts,
        pg_tools,
    ):
        """GIVEN an environment with no source at all
        WHEN ``refresh --from-dataset --load-into`` runs
        THEN the artifact, its coverage and the merged tables all describe the
        committed dataset, and no key set is exported or read."""
        artifact = tmp_path / "dataset.dump"

        result = _refresh(
            "--from-dataset",
            "--keys-from",
            database_url,
            "--load-into",
            database_url,
            "--force",
            "--schema",
            "referentiel_load",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        assert "Reading the committed referentiel dataset" in result.output
        assert "Exporting the keys" not in result.output
        assert "serves public.referentiel_*" in result.output
        assert not (tmp_path / "keys.json").exists()
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        assert coverage["mode"] == "dataset"
        assert coverage["counts"] == DATASET_ROWS
        # the file the rows came from travels with the coverage: which version
        # of the cross-repo contract an environment loaded is answerable
        assert coverage["dataset"]["file"] == DATASET_PATH.name
        assert coverage["dataset"]["sha256"]
        assert await merged_counts() == {
            f"public.referentiel_{name}": rows for name, rows in DATASET_ROWS.items()
        }


class TestLoadLocalDataset:
    """The local dataset, derived from the app rows the fixtures loaded."""

    async def test_the_fixtures_dataset_is_promoted_into_the_merged_tables(
        self, database_url, app_fixtures, clean_referentiel_dataset, merged_counts
    ):
        with open_connection(database_url) as conn:
            counts = materialize_fixtures(conn)
            loaded = promote_shadow(conn)

        assert counts == {
            "rnb": FIXTURE_RNB_IDS,
            "adresse": FIXTURE_ADRESSES,
            "parcelle": FIXTURE_PARCELS,
        }
        assert loaded == counts
        assert await merged_counts() == {
            "public.referentiel_rnb": FIXTURE_RNB_IDS,
            "public.referentiel_adresse": FIXTURE_ADRESSES,
            "public.referentiel_parcelle": FIXTURE_PARCELS,
        }
        with open_connection(database_url) as conn:
            assert (
                conn.execute(
                    "SELECT to_regclass('referentiel_load.rnb') IS NOT NULL"
                ).fetchone()[0]
                is False
            )

    @pytest.mark.parametrize(
        ("table", "expected"),
        [
            (
                "referentiel_rnb",
                {
                    "referentiel_rnb_pkey": "btree",
                    "idx_referentiel_rnb_emprise": "gist",
                    "idx_referentiel_rnb_position": "gist",
                    "idx_referentiel_rnb_cle_interop_ban": "gin",
                },
            ),
            (
                "referentiel_adresse",
                {
                    "referentiel_adresse_pkey": "btree",
                    "idx_referentiel_adresse_position": "gist",
                },
            ),
            (
                "referentiel_parcelle",
                {
                    "referentiel_parcelle_pkey": "btree",
                    "idx_referentiel_parcelle_emprise": "gist",
                },
            ),
        ],
    )
    async def test_the_promoted_tables_keep_the_canonical_objects(
        self,
        integration_engine,
        database_url,
        app_fixtures,
        clean_referentiel_dataset,
        table,
        expected,
    ):
        """The loader, not the dump, owns the primary keys and the indexes: this
        is what ``alembic check`` compares afterwards — and the three primary
        keys are real constraints (``contype = 'p'``), not bare unique
        indexes."""
        with open_connection(database_url) as conn:
            materialize_fixtures(conn)
            promote_shadow(conn)

        async with integration_engine.connect() as conn:
            indexes = {
                row.name: row.method
                for row in await conn.execute(
                    text(
                        """
                        SELECT i.relname AS name, am.amname AS method
                        FROM pg_index ix
                        JOIN pg_class t ON t.oid = ix.indrelid
                        JOIN pg_class i ON i.oid = ix.indexrelid
                        JOIN pg_am am ON am.oid = i.relam
                        WHERE t.relname = :table
                        """
                    ),
                    {"table": table},
                )
            }
            primary_key = (
                (
                    await conn.execute(
                        text(
                            "SELECT conname FROM pg_constraint"
                            " WHERE conrelid = to_regclass(:table)"
                            "   AND contype = 'p'"
                        ),
                        {"table": table},
                    )
                )
                .scalars()
                .all()
            )

        assert indexes == expected
        assert primary_key == [f"{table}_pkey"]

    async def test_the_comments_and_the_typmod_survive_the_load(
        self, integration_engine, database_url, app_fixtures, clean_referentiel_dataset
    ):
        """``CREATE TABLE (LIKE …)`` keeps the typmod but not the comments, and
        ``alembic check`` compares both."""
        with open_connection(database_url) as conn:
            materialize_fixtures(conn)
            promote_shadow(conn)

        async with integration_engine.connect() as conn:
            comment = (
                await conn.execute(
                    text(
                        "SELECT col_description(a.attrelid, a.attnum)"
                        " FROM pg_attribute a"
                        " WHERE a.attrelid = 'referentiel_rnb'::regclass"
                        "   AND a.attname = 'hauteur'"
                    )
                )
            ).scalar_one()
            geometry = (
                await conn.execute(
                    text(
                        "SELECT type, srid FROM geometry_columns"
                        " WHERE f_table_schema = 'public'"
                        "   AND f_table_name = 'referentiel_rnb'"
                        "   AND f_geometry_column = 'emprise'"
                    )
                )
            ).one()

        assert comment == "Hauteur du bâtiment, en centimètres."
        # the sample is not a shapeless geometry column
        assert (geometry.type, geometry.srid) == ("MULTIPOLYGON", 4326)

    async def test_the_work_schema_is_gone_after_the_promotion(
        self, database_url, app_fixtures, clean_referentiel_dataset
    ):
        with open_connection(database_url) as conn:
            materialize_fixtures(conn)
            promote_shadow(conn)
            left = conn.execute(
                "SELECT to_regclass('referentiel_sample.rnb') IS NOT NULL"
            ).fetchone()[0]

        assert left is False


class TestLoadedDatasetFeedsTheQueries:
    async def test_the_app_rows_resolve_in_the_loaded_tables(
        self, integration_engine, database_url, app_fixtures, clean_referentiel_dataset
    ):
        """The point of the sample: the app's own rows join the merged tables,
        which is what makes a site editable and a new one creatable."""
        with open_connection(database_url) as conn:
            materialize_fixtures(conn)
            promote_shadow(conn)

        async with integration_engine.connect() as conn:
            addresses = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM adresse a
                        JOIN referentiel_adresse r
                          ON r.cle_interop_ban = a.cle_interop_ban
                        """
                    )
                )
            ).scalar_one()
            parcels = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM site_parcelle sp
                        JOIN referentiel_parcelle r
                          ON r.reference_cadastrale = sp.reference_cadastrale
                        """
                    )
                )
            ).scalar_one()
            buildings = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM batiment_rnb br
                        JOIN referentiel_rnb r ON r.rnb_id = br.rnb_id
                        """
                    )
                )
            ).scalar_one()

        assert addresses == FIXTURE_ADRESSES
        assert parcels == FIXTURE_PARCELS
        assert buildings == FIXTURE_RNB_IDS


class TestLegacySource:
    """The data team's ``referentiel`` schema: the shape of the production load."""

    async def test_detects_the_data_team_schema(self, database_url, legacy_source):
        with open_connection(database_url) as conn:
            layout = detect_source(conn)

        assert layout.label == "legacy"
        assert layout.rnb == ("referentiel", "rnb")
        assert layout.adresse == ("referentiel", "adresse")

    async def test_builds_the_same_selection_from_it(
        self, tmp_path: Path, database_url, legacy_source, pg_tools
    ):
        pg_dump, _ = pg_tools
        artifact = tmp_path / "sample.dump"

        coverage = build_sample(
            SampleKeys(
                parcelle_references=(PARCELLE_KEY, PARCELLE_WITHOUT_EMPRISE_KEY),
                rnb_ids=(RNB_KEY,),
                adresse_keys=(ADRESSE_KEY,),
                areas=(AreaRank(COMMUNE_AREA, "49328 Saumur", "49328", None, 2),),
                generated_at="2026-11-10T08:00:00+00:00",
                database="test",
            ),
            source_url=database_url,
            output=artifact,
            pg_dump=pg_dump,
        )

        assert coverage["source"] == {"layout": "legacy"}
        assert coverage["closure"]["parcelle"]["rows"] == 2
        assert coverage["closure"]["rnb"]["rows"] == 1
        assert coverage["geography"]["areas"][0]["code_insee"] == "49328"
        assert artifact.exists()


class TestTheOneCommand:
    """``refresh``: the keys, the artifact and the load, in a single run."""

    async def test_the_local_dataset_goes_all_the_way_to_the_merged_tables(
        self,
        tmp_path: Path,
        database_url,
        app_fixtures,
        clean_referentiel_dataset,
        merged_counts,
        pg_tools,
    ):
        """GIVEN the committed app fixtures
        WHEN ``refresh --from-fixtures --load-into`` runs on a schema of its own
        THEN the artifact, its coverage and the merged tables all describe the
        local dataset: no separate export, build and load."""
        artifact = tmp_path / "sample.dump"

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            database_url,
            "--load-into",
            database_url,
            "--force",
            "--schema",
            "referentiel_load",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        assert "Exporting the keys" not in result.output
        assert f"rnb {FIXTURE_RNB_IDS}" in result.output
        assert "serves public.referentiel_*" in result.output
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        assert coverage["mode"] == "fixtures"
        assert coverage["counts"] == {
            "rnb": FIXTURE_RNB_IDS,
            "adresse": FIXTURE_ADRESSES,
            "parcelle": FIXTURE_PARCELS,
        }
        assert coverage["artifact"]["sha256"]
        assert await merged_counts() == {
            "public.referentiel_rnb": FIXTURE_RNB_IDS,
            "public.referentiel_adresse": FIXTURE_ADRESSES,
            "public.referentiel_parcelle": FIXTURE_PARCELS,
        }
        # the loader owns the comment: the work tables it dumps carry none
        # (`CREATE TABLE (LIKE …)` copies no comment) and `promote_shadow` puts
        # the canonical one back — `alembic check` compares it
        with open_connection(database_url) as conn:
            comment = conn.execute(
                "SELECT col_description(a.attrelid, a.attnum)"
                " FROM pg_attribute a"
                " WHERE a.attrelid = to_regclass('public.referentiel_rnb')"
                "   AND a.attname = 'hauteur'"
            ).fetchone()[0]
        assert comment == "Hauteur du bâtiment, en centimètres."

    async def test_a_refresh_without_a_target_stops_at_the_artifact(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        merged_counts,
        pg_tools,
    ):
        """GIVEN no --load-into
        WHEN ``refresh`` builds its sample
        THEN the artifact and its coverage are written and the merged tables
        are left exactly as they were. The geography is drawn: this database
        holds no organisme public to rank."""
        artifact = tmp_path / "sample.dump"
        filter_path = tmp_path / "area.geojson"
        filter_path.write_text(json.dumps(GEOJSON_AREA_SQUARE), encoding="utf-8")
        before = await merged_counts()

        result = _refresh(
            "--keys-from",
            database_url,
            "--source-url",
            database_url,
            "--geojson-file",
            str(filter_path),
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        assert "No --load-into" in result.output
        assert artifact.exists()
        assert (tmp_path / "coverage.json").exists()
        assert await merged_counts() == before

    async def test_the_load_is_refused_where_the_full_dataset_is_served(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        merged_counts,
        monkeypatch,
    ):
        """GIVEN ENVIRONMENT names an environment that serves the full dataset
        WHEN a refresh names a load target
        THEN it stops before building anything and leaves the merged tables
        exactly as they were."""
        artifact = tmp_path / "sample.dump"
        before = await merged_counts()
        monkeypatch.setattr(
            referentiel_sample_module,
            "get_settings",
            lambda: SimpleNamespace(environment="ademe-production"),
        )

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            database_url,
            "--load-into",
            database_url,
            "--force",
            "--output",
            str(artifact),
        )

        assert result.exit_code == 1
        assert "does not run on a sample" in result.output
        assert not artifact.exists()
        assert await merged_counts() == before

    async def test_the_keys_are_written_next_to_the_artifact_and_reused(
        self,
        tmp_path: Path,
        database_url,
        app_fixtures,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """GIVEN the committed fixtures
        WHEN a first refresh exports the keys, then a second one is given
        ``--keys``
        THEN the key file sits next to the artifact and the second run never
        reads the golden database again."""
        artifact = tmp_path / "sample.dump"

        first = _refresh(
            "--keys-from",
            database_url,
            "--source-url",
            database_url,
            "--op",
            VINCENNES_OP,
            *_artefact_arguments(pg_tools, artifact),
        )

        assert first.exit_code == 0, first.output
        assert "Exporting the keys" in first.output
        keys_path = tmp_path / "keys.json"
        assert read_keys(keys_path).counts == {
            "parcelle_references": FIXTURE_PARCELS,
            "rnb_ids": FIXTURE_RNB_IDS,
            "adresse_keys": FIXTURE_ADRESSES,
            "areas": 1,
        }

        second = _refresh(
            "--keys",
            str(keys_path),
            "--source-url",
            database_url,
            *_artefact_arguments(pg_tools, artifact),
        )

        assert second.exit_code == 0, second.output
        assert "Reusing the keys" in second.output
        assert "Exporting the keys" not in second.output

    async def test_a_refresh_ranked_by_ops_publishes_the_geography_it_took(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        two_ops_with_a_site,
        clean_referentiel_dataset,
        merged_counts,
        pg_tools,
    ):
        """GIVEN a golden database whose only right points at one OP
        WHEN the refresh names that OP
        THEN the coverage says how the geography was ranked and which OP it
        came from, and the load brings its commune's addresses."""
        artifact = tmp_path / "sample.dump"

        result = _refresh(
            "--keys-from",
            database_url,
            "--source-url",
            database_url,
            "--rank-by",
            "ops",
            "--op",
            VINCENNES_OP,
            "--load-into",
            database_url,
            "--force",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        assert coverage["geography"]["rank_by"] == RANK_BY_OPS
        assert coverage["geography"]["areas"][0]["kind"] == COMMUNE_AREA
        assert coverage["geography"]["areas"][0]["op_id"] == VINCENNES_OP
        assert coverage["keys"]["ops"] == [VINCENNES_OP]
        assert (await merged_counts())["public.referentiel_adresse"] > 0

    async def test_a_dump_of_another_schema_is_refused_before_the_restore(
        self,
        tmp_path: Path,
        database_url,
        app_fixtures,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """The TOC is a whitelist, checked before the target database is
        touched: an artifact that does not hold the three tables of the work
        schema leaves no trace in it."""
        _, pg_restore = pg_tools
        artifact = tmp_path / "sample.dump"
        _refresh(
            "--from-fixtures",
            "--keys-from",
            database_url,
            *_artefact_arguments(pg_tools, artifact),
        )

        with pytest.raises(ReferentielSampleError, match="holds no table"):
            load_sample(
                artifact,
                database_url=database_url,
                schema="referentiel_another_name",
                pg_restore=pg_restore,
            )
        with open_connection(database_url) as conn:
            created = conn.execute(
                "SELECT to_regclass('referentiel_another_name.rnb') IS NOT NULL"
            ).fetchone()[0]
        assert created is False

    async def test_a_sample_built_from_a_full_source_holds_its_selection(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """WHEN a sample is rebuilt from saved keys against the merged tables
        THEN its coverage describes the closure and the covered commune, and
        the load brings exactly those rows back."""
        artifact = tmp_path / "sample.dump"
        keys_path = write_keys(
            tmp_path / "keys.json",
            SampleKeys(
                parcelle_references=(PARCELLE_KEY,),
                rnb_ids=(RNB_KEY,),
                adresse_keys=(ADRESSE_KEY,),
                areas=(AreaRank(COMMUNE_AREA, "49328 Saumur", "49328", None, 2),),
                generated_at="2026-11-10T08:00:00+00:00",
                database="test",
            ),
        )

        result = _refresh(
            "--keys",
            str(keys_path),
            "--source-url",
            database_url,
            "--load-into",
            database_url,
            "--force",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        assert coverage["source"] == {"layout": "merged"}
        assert coverage["closure"]["parcelle"]["rows"] == 1
        assert coverage["closure"]["rnb"]["rows"] == 1
        assert coverage["geography"]["rank_by"] == RANK_BY_OPS
        assert coverage["geography"]["areas"][0]["code_insee"] == "49328"
        assert coverage["geography"]["first_excluded"] is None
        with open_connection(database_url) as conn:
            # neither the build nor the load leaves its work schema behind
            assert (
                conn.execute(
                    "SELECT to_regclass('referentiel_sample.rnb') IS NOT NULL"
                ).fetchone()[0]
                is False
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_rnb WHERE rnb_id = %s",
                    (RNB_KEY,),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_parcelle"
                    " WHERE reference_cadastrale = %s",
                    (PARCELLE_KEY,),
                ).fetchone()[0]
                == 1
            )
            # an address of the covered commune, which the closure alone would
            # not have kept
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_adresse"
                    " WHERE cle_interop_ban = %s",
                    (ADRESSE_WITHOUT_POSITION_KEY,),
                ).fetchone()[0]
                == 1
            )

    async def test_an_unreachable_commune_leaves_the_closure_alone(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """A commune whose addresses carry no coordinate cannot be measured, so
        the sample falls back to the closure — and neither the parcels without
        an outline nor the buildings of the closure's neighbours come along."""
        artifact = tmp_path / "sample.dump"
        keys_path = write_keys(
            tmp_path / "keys.json",
            SampleKeys(
                parcelle_references=(PARCELLE_KEY,),
                rnb_ids=(RNB_KEY,),
                adresse_keys=(ADRESSE_KEY,),
                areas=(AreaRank(COMMUNE_AREA, "75056 Paris", "75056", None, 1),),
                generated_at="2026-11-10T08:00:00+00:00",
                database="test",
            ),
        )

        result = _refresh(
            "--keys",
            str(keys_path),
            "--source-url",
            database_url,
            "--load-into",
            database_url,
            "--force",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code == 0, result.output
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        assert coverage["geography"]["areas"] == []
        assert coverage["geography"]["first_excluded"] is None
        with open_connection(database_url) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_adresse"
                    " WHERE cle_interop_ban = %s",
                    (ADRESSE_NEIGHBOUR_KEY,),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_parcelle"
                    " WHERE reference_cadastrale = %s",
                    (PARCELLE_WITHOUT_EMPRISE_KEY,),
                ).fetchone()[0]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM public.referentiel_rnb WHERE rnb_id = %s",
                    (RNB_WITHOUT_EMPRISE_KEY,),
                ).fetchone()[0]
                == 0
            )

    async def test_a_geojson_filter_goes_all_the_way_and_is_reused(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """GIVEN a GeoJSON file
        WHEN a refresh builds from it, then a second run is given ``--keys``
        THEN the artifact holds what the polygon covers, coverage.json says it
        was taken without a cap — and the polygon is in keys.json, so the area
        survives the file it came from."""
        filter_path = tmp_path / "area.geojson"
        filter_path.write_text(
            json.dumps(
                {
                    "type": "Feature",
                    "properties": {"nom": "Saumur"},
                    "geometry": GEOJSON_AREA_SQUARE,
                }
            ),
            encoding="utf-8",
        )
        artifact = tmp_path / "sample.dump"

        first = _refresh(
            "--keys-from",
            database_url,
            "--source-url",
            database_url,
            "--geojson-file",
            str(filter_path),
            *_artefact_arguments(pg_tools, artifact),
        )

        assert first.exit_code == 0, first.output
        coverage = json.loads((tmp_path / "coverage.json").read_text())
        geography = coverage["geography"]
        assert geography["rank_by"] == RANK_BY_GEOJSON
        assert geography["cap_bytes"] is None
        assert geography["first_excluded"] is None
        assert geography["areas"][0]["kind"] == GEOJSON_AREA
        assert geography["areas"][0]["label"] == filter_path.name
        assert geography["areas"][0]["geometry"] == GEOJSON_AREA_SQUARE
        assert coverage["counts"] == {"rnb": 4, "adresse": 4, "parcelle": 1}

        keys_path = tmp_path / "keys.json"
        keys = read_keys(keys_path)
        assert keys.rank_by == RANK_BY_GEOJSON
        assert keys.areas[0].geometry == GEOJSON_AREA_SQUARE

        # the file can go: the key set carries the polygon
        filter_path.unlink()
        second = _refresh(
            "--keys",
            str(keys_path),
            "--source-url",
            database_url,
            *_artefact_arguments(pg_tools, artifact),
        )

        assert second.exit_code == 0, second.output
        assert "Reusing the keys" in second.output
        again = json.loads((tmp_path / "coverage.json").read_text())
        assert again["counts"] == coverage["counts"]
        assert again["geography"]["areas"][0]["geometry"] == GEOJSON_AREA_SQUARE
        # the reused key set is a geojson one: the build is still uncapped
        assert again["geography"]["cap_bytes"] is None


class TestLoadGuards:
    async def test_an_empty_refresh_does_not_replace_the_current_dataset(
        self,
        tmp_path: Path,
        database_url,
        referentiel_dataset,
        clean_referentiel_dataset,
        pg_tools,
    ):
        """A truncated dump, or the artifact of the wrong thing, must not empty a
        populated environment. A fixtures dataset over an application database
        that holds no row is exactly that: three empty tables, and the load has
        to refuse them without touching what is there."""
        artifact = tmp_path / "sample.dump"

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            database_url,
            "--load-into",
            database_url,
            "--force",
            *_artefact_arguments(pg_tools, artifact),
        )

        assert result.exit_code != 0
        assert "holds no row" in result.output
        with open_connection(database_url) as conn:
            kept = conn.execute(
                "SELECT count(*) FROM public.referentiel_rnb WHERE rnb_id = %s",
                (RNB_KEY,),
            ).fetchone()[0]
        assert kept == 1

    async def test_an_artifact_that_is_not_the_one_described_is_refused(
        self, tmp_path: Path, database_url, referentiel_dataset
    ):
        """The load verifies the SHA-256 of the coverage before replacing
        anything."""
        artifact = tmp_path / "sample.dump"
        artifact.write_bytes(b"not that artifact")
        coverage = tmp_path / "coverage.json"
        coverage.write_text(
            json.dumps({"artifact": {"file": "sample.dump", "sha256": "0" * 64}}),
            encoding="utf-8",
        )

        with pytest.raises(ReferentielSampleError, match="does not match the SHA-256"):
            verify_artifact(artifact, read_coverage(coverage))


class TestCleanup:
    async def test_the_cleanup_leaves_the_merged_tables_empty(
        self,
        database_url,
        app_fixtures,
        session_factory,
        clean_referentiel_dataset,
        merged_counts,
    ):
        """The cleanup helper is what keeps ``test_referentiel_tables`` green."""
        with open_connection(database_url) as conn:
            materialize_fixtures(conn)
            promote_shadow(conn)

        assert (await merged_counts())["public.referentiel_rnb"] == FIXTURE_RNB_IDS

        # what the fixture does at teardown, asserted here instead of trusted
        await clean_referentiel_tables(session_factory)

        assert await merged_counts() == dict.fromkeys(MERGED_TABLES, 0)
