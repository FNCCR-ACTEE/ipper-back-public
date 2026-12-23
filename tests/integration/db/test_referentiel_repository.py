"""SQL semantics of the referentiel read path, on a real database.

What is pinned here is :mod:`app.services.referentiel_repository`, query by
query: the key lookups, the area-ratio discovery rule, the displayable
predicate applied before the limit, both axes of the GiST prefilter, and the
distance ordering the truncation relies on. The row shapes and the HTTP
contracts are covered by ``tests/integration/controllers/test_referentiel.py``.

The synthetic rows are placed far from any French reference data — mostly over
the ocean or in neighbouring countries — so the assertions do not depend on a
loaded dataset, and the integration database starts with empty ``referentiel_*``
tables (the migration creates them empty, and its test asserts nothing loads
them).

Every test runs in the ``integration_db_session`` savepoint and leaves no row
behind.
"""

import json
import math
from typing import Any

import pytest
from shapely import wkt
from shapely.geometry import MultiPolygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.referentiel import ReferentielUnavailableError
from app.models import Adresse
from app.services import referentiel_repository as repository


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def box(lon: float, lat: float, dlon: float, dlat: float) -> BaseGeometry:
    """A ``dlon`` x ``dlat`` degrees rectangle."""
    return wkt.loads(
        f"POLYGON(({lon} {lat}, {lon + dlon} {lat}, {lon + dlon} {lat + dlat}, "
        f"{lon} {lat + dlat}, {lon} {lat}))"
    )


def point(lon: float, lat: float) -> BaseGeometry:
    return wkt.loads(f"POINT({lon} {lat})")


def multipolygon(*geometries: BaseGeometry) -> BaseGeometry:
    return MultiPolygon([geometry for geometry in geometries])


async def insert_rnb(
    session: AsyncSession,
    rnb_id: str,
    emprise: BaseGeometry | None,
    lon: float,
    lat: float,
    cle_interop_ban: tuple[str, ...] = (),
    hauteur: int | None = None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO referentiel_rnb"
            " (rnb_id, emprise, position, cle_interop_ban, hauteur)"
            " VALUES (:rnb_id,"
            "  ST_Multi(ST_GeomFromText(:emprise, 4326)),"
            "  ST_SetSRID(ST_MakePoint(:lon, :lat), 4326),"
            "  CAST(:keys AS text[]), :hauteur)"
        ),
        {
            "rnb_id": rnb_id,
            "emprise": emprise.wkt if emprise is not None else None,
            "lon": lon,
            "lat": lat,
            "keys": list(cle_interop_ban),
            "hauteur": hauteur,
        },
    )


async def insert_adresse(
    session: AsyncSession,
    cle_interop_ban: str,
    lon: float,
    lat: float,
    numero: int | None = 1,
    nom_voie: str | None = "Rue Test",
    position: bool = True,
) -> None:
    await session.execute(
        text(
            "INSERT INTO referentiel_adresse"
            " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
            "  nom_commune, nom_ld, position)"
            " VALUES (:cle, :numero, NULL, :voie, '00000', '00000', 'Test', NULL,"
            "  CASE WHEN :with_position THEN"
            "   ST_SetSRID(ST_MakePoint(:lon, :lat), 4326) ELSE NULL END)"
        ),
        {
            "cle": cle_interop_ban,
            "numero": numero,
            "voie": nom_voie,
            "lon": lon,
            "lat": lat,
            "with_position": position,
        },
    )


async def insert_adresse_at(
    session: AsyncSession,
    cle_interop_ban: str,
    lon: float,
    lat: float,
    distance_m: float,
    azimuth_deg: float = 90,
    numero: int | None = 1,
    nom_voie: str | None = "Rue Test",
) -> None:
    """Insert an address *distance_m* metres from (lon, lat), due east."""
    await session.execute(
        text(
            "INSERT INTO referentiel_adresse"
            " (cle_interop_ban, numero, nom_voie, code_postal, code_insee,"
            "  nom_commune, position)"
            " VALUES (:cle, :numero, :voie, '00000', '00000', 'Test',"
            "  ST_Project(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,"
            "   :distance, radians(:azimuth))::geometry)"
        ),
        {
            "cle": cle_interop_ban,
            "numero": numero,
            "voie": nom_voie,
            "lon": lon,
            "lat": lat,
            "distance": distance_m,
            "azimuth": azimuth_deg,
        },
    )


async def insert_parcelle(
    session: AsyncSession, reference: str, emprise: BaseGeometry | None
) -> None:
    await session.execute(
        text(
            "INSERT INTO referentiel_parcelle (reference_cadastrale, emprise)"
            " VALUES (:reference, ST_Multi(ST_GeomFromText(:emprise, 4326)))"
        ),
        {
            "reference": reference,
            "emprise": emprise.wkt if emprise is not None else None,
        },
    )


async def intersection_ratio(
    session: AsyncSession, rnb_id: str, geometry: BaseGeometry
) -> float:
    """Area share of the footprint inside *geometry* (the business rule)."""
    return (
        await session.execute(
            text(
                "SELECT ST_Area(ST_Intersection(r.emprise,"
                " ST_GeomFromText(:wkt, 4326))::geography)"
                " / ST_Area(r.emprise::geography)"
                " FROM referentiel_rnb r WHERE r.rnb_id = :rnb_id"
            ),
            {"wkt": geometry.wkt, "rnb_id": rnb_id},
        )
    ).scalar()


#: The ratio the boundary tests below exercise: the query is parameterised, and
#: half of the footprint is the clearest share to reason about. The value the
#: application passes (``RNB_IN_POLYGON_AREA_RATIO``) is pinned in
#: ``tests/unit/schemas/test_referentiel.py``.
RATIO = 0.5


async def rnbs_for_emprise(
    session: AsyncSession,
    geometry: BaseGeometry,
    ratio: float = RATIO,
    limit: int = 1000,
) -> list[str]:
    rows = await repository.fetch_rnbs_for_emprise_rows(session, geometry, ratio, limit)
    return [row["rnb_id"] for row in rows]


async def addresses_around(
    session: AsyncSession,
    geometry: BaseGeometry,
    rayon_m: int = 100,
    limit: int = 100,
    exclude: list[str] | None = None,
) -> list[dict[str, Any]]:
    return await repository.fetch_addresses_around_rows(
        session, geometry, rayon_m, limit, exclude
    )


# --------------------------------------------------------------------------- #
# fetch_rnb_rows — the key lookup
# --------------------------------------------------------------------------- #


class TestFetchRnbRows:
    """Replace the ``GET /rnb?rnb_id=in.(…)`` filter, without its page cap."""

    async def test_returns_the_geometry_and_the_height(self, integration_db_session):
        """GIVEN a building with a footprint, a position, two BAN keys and a height
        WHEN buildings are looked up by id
        THEN the row comes back with its GeoJSON position, its MultiPolygon
        footprint and the height in centimetres."""
        await insert_rnb(
            integration_db_session,
            "RNB1",
            box(-1.002, 47.0, 0.004, 0.004),
            -1.0,
            47.002,
            cle_interop_ban=("BAN_A", "BAN_B"),
            hauteur=1250,
        )

        rows = await repository.fetch_rnb_rows(integration_db_session, ["RNB1"])

        assert len(rows) == 1
        row = rows[0]
        assert row["rnb_id"] == "RNB1"
        assert row["cle_interop_ban"] == ["BAN_A", "BAN_B"]
        # The unit is not in the name: centimetres, an integer.
        assert row["hauteur"] == 1250
        assert row["position"]["type"] == "Point"
        assert row["position"]["coordinates"] == [-1.0, 47.002]
        assert row["emprise"]["type"] == "MultiPolygon"

    async def test_height_is_null_when_unknown(self, integration_db_session):
        """GIVEN a building with no height and no footprint
        WHEN it is looked up by id
        THEN both come back null and the row is still returned."""
        await insert_rnb(
            integration_db_session, "RNB-NO-HEIGHT", None, -1.0, 47.0, hauteur=None
        )

        rows = await repository.fetch_rnb_rows(
            integration_db_session, ["RNB-NO-HEIGHT"]
        )

        assert rows[0]["hauteur"] is None
        # ... and a building without a footprint is still a row, with no emprise
        assert rows[0]["emprise"] is None

    async def test_unknown_ids_are_absent(self, integration_db_session):
        """GIVEN one known id and one unknown id
        WHEN buildings are looked up by id
        THEN only the known building is returned."""
        await insert_rnb(integration_db_session, "RNB1", None, -1.0, 47.0)

        rows = await repository.fetch_rnb_rows(
            integration_db_session, ["RNB1", "RNB-UNKNOWN"]
        )

        assert [row["rnb_id"] for row in rows] == ["RNB1"]

    async def test_more_than_a_hundred_ids_are_not_truncated(
        self, integration_db_session
    ):
        """GIVEN 120 buildings
        WHEN they are all looked up at once
        THEN 120 rows come back, ordered by id.

        No PostgREST ``db-max-rows=100`` cap any more: the API answered
        100 rows whatever the request, which silently lost the buildings
        beyond that — a site with more than 100 of them got a partial
        suggestion list. The SQL lookup has no page size."""
        for index in range(120):
            await insert_rnb(
                integration_db_session, f"RNB-{index:03d}", None, -1.0, 47.0
            )

        rows = await repository.fetch_rnb_rows(
            integration_db_session, [f"RNB-{index:03d}" for index in range(120)]
        )

        assert len(rows) == 120
        # Deterministic order, unlike the physical order PostgREST returned.
        assert [row["rnb_id"] for row in rows] == sorted(row["rnb_id"] for row in rows)


# --------------------------------------------------------------------------- #
# fetch_adresse_rows / fetch_parcelle_rows
# --------------------------------------------------------------------------- #


class TestFetchAdresseRows:
    async def test_returns_the_full_label(self, integration_db_session):
        """GIVEN a BAN address with its label fields
        WHEN it is looked up by key
        THEN every label field and the position come back."""
        await insert_adresse(integration_db_session, "BAN_A", -1.0, 47.0, numero=12)

        rows = await repository.fetch_adresse_rows(integration_db_session, ["BAN_A"])

        assert rows == [
            {
                "cle_interop_ban": "BAN_A",
                "numero": 12,
                "rep": None,
                "nom_voie": "Rue Test",
                "code_postal": "00000",
                "code_insee": "00000",
                "nom_commune": "Test",
                "nom_ld": None,
                "position": {"type": "Point", "coordinates": [-1.0, 47.0]},
            }
        ]

    async def test_position_may_be_absent(self, integration_db_session):
        """GIVEN an address stored without a position
        WHEN it is looked up by key
        THEN the row is returned with a null position."""
        await insert_adresse(
            integration_db_session, "BAN-NO-POSITION", -1.0, 47.0, position=False
        )

        rows = await repository.fetch_adresse_rows(
            integration_db_session, ["BAN-NO-POSITION"]
        )

        assert rows[0]["position"] is None


class TestFetchParcelleRows:
    async def test_returns_the_outline_or_null(self, integration_db_session):
        """GIVEN a parcel with an outline and one without
        WHEN both are looked up by reference
        THEN both are returned, the second with a null emprise."""
        await insert_parcelle(
            integration_db_session, "PAR_A", box(-1.0, 47.0, 0.001, 0.001)
        )
        await insert_parcelle(integration_db_session, "PAR_B", None)

        rows = await repository.fetch_parcelle_rows(
            integration_db_session, ["PAR_A", "PAR_B"]
        )

        assert [row["reference_cadastrale"] for row in rows] == ["PAR_A", "PAR_B"]
        assert rows[0]["emprise"]["type"] == "MultiPolygon"
        assert rows[1]["emprise"] is None


# --------------------------------------------------------------------------- #
# rnbs_for_emprise — the ">=" area-ratio business rule
# --------------------------------------------------------------------------- #


class TestRnbsForEmprise:
    async def test_keeps_rnbs_from_half_of_their_area(self, integration_db_session):
        """GIVEN a building and boxes covering 49 %, 50 % and 51 % of it
        WHEN the buildings of each box are discovered at a 50 % ratio
        THEN 49 % is rejected, while exactly 50 % is already kept (``>=``),
        as well as 51 %.

        The boundary is the ratio parameter, not a constant of the query:
        half is the value exercised here (``RATIO``)."""
        session = integration_db_session
        await insert_rnb(
            session, "RNB-RATIO", box(-20.0, 40.0, 0.001, 0.001), -19.9995, 40.0005
        )

        assert await intersection_ratio(
            session, "RNB-RATIO", box(-20.0, 40.0, 0.00049, 0.001)
        ) == pytest.approx(0.49, abs=1e-6)
        assert await intersection_ratio(
            session, "RNB-RATIO", box(-20.0, 40.0, 0.0005, 0.001)
        ) == pytest.approx(0.50, abs=1e-6)

        assert await rnbs_for_emprise(session, box(-20.0, 40.0, 0.00049, 0.001)) == []
        assert await rnbs_for_emprise(session, box(-20.0, 40.0, 0.0005, 0.001)) == [
            "RNB-RATIO"
        ]
        assert await rnbs_for_emprise(session, box(-20.0, 40.0, 0.00051, 0.001)) == [
            "RNB-RATIO"
        ]

    async def test_excludes_rnbs_that_only_touch(self, integration_db_session):
        """GIVEN a parcel that only touches a building
        WHEN its buildings are discovered
        THEN nothing is found at the 50 % ratio, while ratio 0 finds the
        building: that is the plain ST_Intersects behaviour."""
        session = integration_db_session
        await insert_rnb(
            session, "RNB-TOUCH", box(-19.0, 40.0, 0.001, 0.001), -18.9995, 40.0005
        )
        touching = box(-18.999, 40.0, 0.001, 0.001)

        assert await intersection_ratio(session, "RNB-TOUCH", touching) == 0
        assert await rnbs_for_emprise(session, touching) == []
        # ratio = 0 is the plain ST_Intersects behaviour: touching is enough
        assert await rnbs_for_emprise(session, touching, ratio=0) == ["RNB-TOUCH"]

    async def test_applies_the_rule_to_the_union_of_polygons(
        self, integration_db_session
    ):
        """GIVEN a building under two adjacent parcels covering 45 % each
        WHEN each parcel, then their union, is queried
        THEN neither parcel finds it and the union does.

        This is the "création de site" semantics: the caller passes the
        union of the site's parcelles, and the rule is measured against
        it."""
        session = integration_db_session
        await insert_rnb(
            session, "RNB-UNION", box(-17.0, 40.0, 0.001, 0.001), -16.9995, 40.0005
        )
        parcel_a = box(-17.0, 40.0, 0.00045, 0.001)
        parcel_b = box(-16.99955, 40.0, 0.00045, 0.001)  # adjacent to parcel_a

        assert await intersection_ratio(
            session, "RNB-UNION", parcel_a
        ) == pytest.approx(0.45, abs=1e-6)
        assert await rnbs_for_emprise(session, parcel_a) == []
        assert await rnbs_for_emprise(session, parcel_b) == []
        assert await rnbs_for_emprise(session, unary_union([parcel_a, parcel_b])) == [
            "RNB-UNION"
        ]

    async def test_orders_by_distance_then_honours_the_limit(
        self, integration_db_session
    ):
        """GIVEN two buildings of the query box, one on its centroid
        WHEN the discovery runs with a large limit, then with one row
        THEN the nearest comes first, and the limit cuts after it."""
        session = integration_db_session
        await insert_rnb(
            session, "RNB-LIMIT-1", box(-14.0, 40.0, 0.001, 0.001), -13.9995, 40.0005
        )
        await insert_rnb(
            session, "RNB-LIMIT-2", box(-14.0, 40.0, 0.001, 0.001), -13.9985, 40.0005
        )

        # Ranked by distance from the position to the centroid of the query
        # geometry (then by rnb_id): RNB-LIMIT-1 sits on the centroid.
        assert await rnbs_for_emprise(
            session, box(-14.0, 40.0, 0.001, 0.001), limit=100
        ) == ["RNB-LIMIT-1", "RNB-LIMIT-2"]
        assert await rnbs_for_emprise(
            session, box(-14.0, 40.0, 0.001, 0.001), limit=1
        ) == ["RNB-LIMIT-1"]

    async def test_a_building_without_footprint_is_never_discovered(
        self, integration_db_session
    ):
        """GIVEN a building without a footprint, positioned inside the box
        WHEN the discovery runs
        THEN it is not returned: with no area there is no ratio to
        compute."""
        session = integration_db_session
        await insert_rnb(session, "RNB-NO-EMPRISE", None, -13.0, 40.0)

        assert await rnbs_for_emprise(session, box(-13.001, 40.0, 0.002, 0.001)) == []

    async def test_the_answer_carries_the_ban_keys_and_the_position(
        self, integration_db_session
    ):
        """GIVEN a discovered building
        WHEN the discovery returns its rows
        THEN each row carries the BAN keys and the lon/lat of the
        building."""
        session = integration_db_session
        await insert_rnb(
            session,
            "RNB-KEYS",
            box(-12.0, 40.0, 0.001, 0.001),
            -11.9995,
            40.0005,
            cle_interop_ban=("BAN_A", "BAN_B"),
        )

        rows = await repository.fetch_rnbs_for_emprise_rows(
            session, box(-12.0, 40.0, 0.001, 0.001), 0.5, 1000
        )

        assert rows == [
            {
                "rnb_id": "RNB-KEYS",
                "cle_interop_ban": ["BAN_A", "BAN_B"],
                "lon": -11.9995,
                "lat": 40.0005,
            }
        ]


# --------------------------------------------------------------------------- #
# addresses_around — tier 2
# --------------------------------------------------------------------------- #


class TestAddressesAround:
    async def test_returns_only_labelled_addresses(self, integration_db_session):
        """GIVEN three addresses in range, one labelled, two missing a label
        WHEN the nearby search runs
        THEN only the labelled one is suggested.

        An address without a label is not a suggestion: the front-end
        renders an address from ``numero``, ``nom_voie``, ``code_postal``,
        ``code_insee`` and ``nom_commune`` and drops a suggestion in which
        one of them is missing."""
        session = integration_db_session
        lon, lat = -8.0, 43.0
        await insert_adresse_at(session, "ADR-NO-NUMERO", lon, lat, 10, numero=None)
        await insert_adresse_at(session, "ADR-NO-VOIE", lon, lat, 20, nom_voie=None)
        await insert_adresse_at(session, "ADR-LABELLED", lon, lat, 30)

        rows = await addresses_around(session, point(lon, lat), rayon_m=100)

        assert [row["cle_interop_ban"] for row in rows] == ["ADR-LABELLED"]

        # the two hidden addresses *are* inside the radius: they are dropped by
        # the label predicate, not by the geometry
        in_range = (
            await session.execute(
                text(
                    "SELECT count(*) FROM referentiel_adresse"
                    " WHERE cle_interop_ban LIKE 'ADR-%'"
                    " AND ST_DWithin(position::geography,"
                    "  ST_GeomFromText(:wkt, 4326)::geography, 100)"
                ),
                {"wkt": point(lon, lat).wkt},
            )
        ).scalar()
        assert in_range == 3

    async def test_applies_the_label_predicate_before_the_limit(
        self, integration_db_session
    ):
        """GIVEN five unlabelled addresses nearer than three labelled ones
        WHEN the nearby search is limited to three, then to two
        THEN the labelled ones are returned: the limit counts
        suggestions, not raw rows."""
        session = integration_db_session
        lon, lat = -7.0, 43.0
        for index, distance in enumerate((10, 20, 30, 40, 50), start=1):
            await insert_adresse_at(
                session, f"ADR-HIDDEN-{index}", lon, lat, distance, numero=None
            )
        for index, distance in enumerate((60, 70, 80), start=1):
            await insert_adresse_at(session, f"ADR-SHOWN-{index}", lon, lat, distance)

        rows = await addresses_around(session, point(lon, lat), rayon_m=100, limit=3)

        assert [row["cle_interop_ban"] for row in rows] == [
            "ADR-SHOWN-1",
            "ADR-SHOWN-2",
            "ADR-SHOWN-3",
        ]
        # ... and the limit still truncates: the nearest suggestions win
        assert [
            row["cle_interop_ban"]
            for row in await addresses_around(
                session, point(lon, lat), rayon_m=100, limit=2
            )
        ] == ["ADR-SHOWN-1", "ADR-SHOWN-2"]

    def test_the_predicate_covers_every_displayable_field(self):
        """GIVEN the nearby-search statement
        WHEN its SQL is read back
        THEN it filters on every field the front-end needs to render an address.

        ``code_postal``/``code_insee``/``nom_commune`` are NOT NULL today,
        so their predicate is a no-op on the current table; it keeps the
        query aligned with ``_DISPLAYABLE_FIELDS`` if the table ever relaxes
        them. The statement is asserted on, after stripping its comments, so
        that a commented-out predicate fails."""
        sql = str(repository.ADDRESSES_AROUND)
        body = "\n".join(line.split("--", 1)[0] for line in sql.splitlines()).lower()

        for column in (
            "numero",
            "nom_voie",
            "code_postal",
            "code_insee",
            "nom_commune",
        ):
            assert f"a.{column} is not null" in body, column

    async def test_corrects_the_gist_prefilter_for_latitude(
        self, integration_db_session
    ):
        """GIVEN an address 90 m east of the query point, at latitude 48.85
        WHEN the nearby search runs with a 100 m radius
        THEN it is found and its distance measured, although a naive
        prefilter would have missed it.

        At that latitude a degree of longitude is ~73 km, so expanding
        the query geometry by ``rayon / 111320`` degrees leaves part of
        the radius uncovered."""
        session = integration_db_session
        lon, lat = -5.0, 48.85
        await insert_adresse_at(session, "ADR-90M", lon, lat, 90)
        await insert_adresse_at(session, "ADR-110M", lon, lat, 110)
        await insert_adresse_at(session, "ADR-500M", lon, lat, 500)

        rows = await addresses_around(session, point(lon, lat), rayon_m=100)

        assert [row["cle_interop_ban"] for row in rows] == ["ADR-90M"]
        assert rows[0]["distance_m"] == pytest.approx(90, abs=0.5)
        assert rows[0]["lon"] == pytest.approx(
            lon + 90 / (111320 * math.cos(math.radians(lat))), abs=1e-5
        )

        naive, corrected = (
            await session.execute(
                text(
                    "SELECT a.position && ST_Expand(ST_GeomFromText(:point, 4326),"
                    "  100 / 111320.0) AS naive,"
                    " a.position && ST_Expand(ST_GeomFromText(:point, 4326),"
                    "  (100 / 111320.0) / cos(radians(48.85))) AS corrected"
                    " FROM referentiel_adresse a WHERE a.cle_interop_ban = 'ADR-90M'"
                ),
                {"point": point(lon, lat).wkt},
            )
        ).one()

        # The address is inside the radius but outside the naive prefilter.
        assert naive is False
        assert corrected is True

    async def test_covers_the_north_axis_at_low_latitude(self, integration_db_session):
        """GIVEN two addresses 99.5 m north and south of a point on the equator
        WHEN the nearby search runs with a 100 m radius
        THEN both are found: one delta cannot serve both axes, the
        north/south one is the longer."""
        session = integration_db_session
        lon, lat = -5.0, 0.0
        await insert_adresse_at(session, "ADR-NORTH", lon, lat, 99.5, azimuth_deg=0)
        await insert_adresse_at(session, "ADR-SOUTH", lon, lat, 99.5, azimuth_deg=180)

        rows = await addresses_around(session, point(lon, lat), rayon_m=100)

        assert [row["cle_interop_ban"] for row in rows] == ["ADR-NORTH", "ADR-SOUTH"]
        assert all(row["distance_m"] == pytest.approx(99.5, abs=0.5) for row in rows)

        naive, corrected = (
            await session.execute(
                text(
                    "SELECT a.position && ST_Expand(ST_GeomFromText(:point, 4326),"
                    "  100 / 111320.0) AS naive,"
                    " a.position && ST_Expand(ST_GeomFromText(:point, 4326),"
                    "  100 / 111320.0, 100 / 110574.0) AS corrected"
                    " FROM referentiel_adresse a"
                    " WHERE a.cle_interop_ban = 'ADR-NORTH'"
                ),
                {"point": point(lon, lat).wkt},
            )
        ).one()

        assert naive is False
        assert corrected is True

    async def test_an_address_inside_the_geometry_is_at_distance_zero(
        self, integration_db_session
    ):
        """GIVEN an address inside the query geometry and one 30 m outside
        WHEN the nearby search runs
        THEN both are returned, the first at distance 0."""
        session = integration_db_session
        await insert_adresse(session, "ADR-INSIDE", -16.0005, 41.0005)
        await insert_adresse_at(session, "ADR-30M", -16.0, 41.0, 30)
        polygon = box(-16.001, 41.0, 0.001, 0.001)

        rows = await addresses_around(session, polygon)

        assert [row["cle_interop_ban"] for row in rows] == [
            "ADR-INSIDE",
            "ADR-30M",
        ]
        assert rows[0]["distance_m"] == 0
        assert rows[1]["distance_m"] == pytest.approx(30, abs=0.5)

    async def test_excludes_the_given_keys_and_orders_by_distance(
        self, integration_db_session
    ):
        """GIVEN four addresses at 10, 20, 30 and 40 m
        WHEN the nearby search runs with and without excluded keys
        THEN the nearest come first, the excluded ones are dropped, and
        an empty or NULL exclusion list drops nobody."""
        session = integration_db_session
        for index, distance in enumerate((10, 20, 30, 40), start=1):
            await insert_adresse_at(
                session, f"ADR-LIMIT-{index}", -15.0, 42.0, distance
            )
        query_point = point(-15.0, 42.0)

        rows = await addresses_around(session, query_point, rayon_m=100, limit=2)
        assert [row["cle_interop_ban"] for row in rows] == [
            "ADR-LIMIT-1",
            "ADR-LIMIT-2",
        ]
        assert [row["distance_m"] for row in rows] == sorted(
            row["distance_m"] for row in rows
        )

        excluded = await addresses_around(
            session,
            query_point,
            rayon_m=100,
            limit=2,
            exclude=["ADR-LIMIT-1", "ADR-LIMIT-2"],
        )
        assert [row["cle_interop_ban"] for row in excluded] == [
            "ADR-LIMIT-3",
            "ADR-LIMIT-4",
        ]

        # an empty exclusion list is a no-op (the backend passes the tier 1 keys)
        assert (
            len(
                await addresses_around(
                    session, query_point, rayon_m=100, limit=4, exclude=[]
                )
            )
            == 4
        )
        # ... and so is a NULL one: "<> all (null)" is NULL, it must not drop
        # every row (PostgREST forwarded an explicit JSON null that way).
        assert (
            len(
                await addresses_around(
                    session, query_point, rayon_m=100, limit=4, exclude=None
                )
            )
            == 4
        )

    async def test_breaks_ties_on_the_address_key(self, integration_db_session):
        """GIVEN two addresses at the same distance
        WHEN the nearby search is limited to one
        THEN the smallest key wins, deterministically."""
        session = integration_db_session
        await insert_adresse(session, "ADR-TIE-B", -14.0005, 42.0005)
        await insert_adresse(session, "ADR-TIE-A", -14.0004, 42.0004)

        rows = await addresses_around(
            session, box(-14.001, 42.0, 0.001, 0.001), rayon_m=100, limit=1
        )

        assert [row["cle_interop_ban"] for row in rows] == ["ADR-TIE-A"]
        assert [row["distance_m"] for row in rows] == [0]

    async def test_measures_the_distance_to_the_nearest_part(
        self, integration_db_session
    ):
        """GIVEN a two-part query geometry and one address in each part
        WHEN the nearby search runs
        THEN both are returned at distance 0, each part measured on its own.

        A multipart query geometry is what a site is: two parcels."""
        session = integration_db_session
        await insert_adresse(session, "ADR-MULTI-A", -13.0005, 41.0005)
        await insert_adresse(session, "ADR-MULTI-B", -12.0005, 41.0005)
        query_geometry = multipolygon(
            box(-13.001, 41.0, 0.001, 0.001),
            box(-12.001, 41.0, 0.001, 0.001),
        )

        rows = await addresses_around(session, query_geometry, rayon_m=100)

        assert [row["cle_interop_ban"] for row in rows] == [
            "ADR-MULTI-A",
            "ADR-MULTI-B",
        ]
        assert [row["distance_m"] for row in rows] == [0, 0]

    async def test_ignores_addresses_beyond_the_radius(self, integration_db_session):
        """GIVEN an address 200 m away
        WHEN the nearby search runs at 100 m, then at 500 m
        THEN it is absent, then present."""
        session = integration_db_session
        await insert_adresse_at(session, "ADR-OUTSIDE", -11.0, 42.0, 200)

        assert await addresses_around(session, point(-11.0, 42.0), rayon_m=100) == []
        assert (
            len(await addresses_around(session, point(-11.0, 42.0), rayon_m=500)) == 1
        )

    async def test_addresses_without_position_are_never_returned(
        self, integration_db_session
    ):
        """GIVEN an address without a position
        WHEN the nearby search runs around it
        THEN it is not returned."""
        session = integration_db_session
        await insert_adresse(session, "ADR-NO-POSITION", -10.5, 41.0, position=False)

        assert await addresses_around(session, point(-10.5, 41.0), rayon_m=100) == []


# --------------------------------------------------------------------------- #
# linked_addresses — tier 1
# --------------------------------------------------------------------------- #


class TestLinkedAddresses:
    async def test_returns_one_row_per_rnb_address_pair(self, integration_db_session):
        """GIVEN two buildings sharing one BAN address
        WHEN the addresses linked to both are fetched
        THEN one row per (building, address) pair comes back, with its
        label and its distance."""
        session = integration_db_session
        await insert_rnb(
            session,
            "RNB-LIEES-A",
            box(-10.0, 40.0, 0.001, 0.001),
            -9.9995,
            40.0005,
            cle_interop_ban=("BAN-A1", "BAN-SHARED"),
        )
        await insert_rnb(
            session,
            "RNB-LIEES-B",
            box(-10.0, 40.0, 0.001, 0.001),
            -9.9995,
            40.0005,
            cle_interop_ban=("BAN-SHARED",),
        )
        await insert_adresse(
            session, "BAN-A1", -9.9995, 40.0005, numero=1, nom_voie="Rue A"
        )
        await insert_adresse_at(session, "BAN-SHARED", -9.9995, 40.0005, 40, numero=2)

        rows = await repository.fetch_linked_address_rows(
            session,
            ["RNB-LIEES-A", "RNB-LIEES-B"],
            point(-9.9995, 40.0005),  # the query geometry holds BAN-A1
        )

        assert [(row["rnb_id"], row["cle_interop_ban"]) for row in rows] == [
            ("RNB-LIEES-A", "BAN-A1"),
            ("RNB-LIEES-A", "BAN-SHARED"),
            ("RNB-LIEES-B", "BAN-SHARED"),
        ]
        assert rows[0]["distance_m"] == 0  # the query geometry holds BAN-A1
        assert rows[1]["distance_m"] == pytest.approx(40, abs=0.5)
        assert rows[0]["numero"] == 1
        assert rows[0]["nom_voie"] == "Rue A"
        assert rows[0]["nom_commune"] == "Test"
        assert rows[0]["lon"] == pytest.approx(-9.9995, abs=1e-6)
        assert rows[0]["lat"] == pytest.approx(40.0005, abs=1e-6)

    async def test_keeps_the_addresses_the_caller_asked_for(
        self, integration_db_session
    ):
        """GIVEN a building whose two addresses are unlabelled
        WHEN the linked addresses are fetched
        THEN both are returned, while the nearby search hides them.

        Tier 1 is not filtered by the label predicate of the tier 2
        search: the RNB ids come from the caller, and the addresses they
        are linked to describe the building the caller is already
        showing."""
        session = integration_db_session
        await insert_rnb(
            session,
            "RNB-LIEES-D",
            box(-9.0, 40.0, 0.001, 0.001),
            -8.9995,
            40.0005,
            cle_interop_ban=("BAN-D1", "BAN-D2"),
        )
        await insert_adresse(session, "BAN-D1", -8.9995, 40.0005, numero=None)
        await insert_adresse(session, "BAN-D2", -8.9995, 40.0005, nom_voie=None)

        rows = await repository.fetch_linked_address_rows(
            session, ["RNB-LIEES-D"], point(-8.9995, 40.0005)
        )

        assert [row["cle_interop_ban"] for row in rows] == ["BAN-D1", "BAN-D2"]
        assert all(row["distance_m"] == 0 for row in rows)
        # ... while tier 2 hides them: they are in range but unlabelled
        assert await addresses_around(session, point(-8.9995, 40.0005)) == []

    async def test_an_address_without_position_has_no_distance(
        self, integration_db_session
    ):
        """GIVEN a linked address stored without a position
        WHEN the linked addresses are fetched
        THEN the row is kept, with a null distance and no lon/lat: the
        column is nullable."""
        session = integration_db_session
        await insert_rnb(
            session,
            "RNB-NO-POSITION",
            box(-8.5, 40.0, 0.001, 0.001),
            -8.4995,
            40.0005,
            cle_interop_ban=("BAN-NO-POSITION",),
        )
        await insert_adresse(
            session, "BAN-NO-POSITION", -8.4995, 40.0005, position=False
        )

        rows = await repository.fetch_linked_address_rows(
            session, ["RNB-NO-POSITION"], point(-8.4995, 40.0005)
        )

        assert rows[0]["cle_interop_ban"] == "BAN-NO-POSITION"
        assert rows[0]["distance_m"] is None
        assert rows[0]["lon"] is None
        assert rows[0]["lat"] is None

    async def test_returns_nothing_for_unknown_or_empty_ids(
        self, integration_db_session
    ):
        """GIVEN an unknown id, then an empty id list
        WHEN the linked addresses are fetched
        THEN both answer an empty list."""
        session = integration_db_session
        await insert_rnb(
            session,
            "RNB-LIEES-C",
            box(-10.0, 40.0, 0.001, 0.001),
            -9.9995,
            40.0005,
            cle_interop_ban=("BAN-C1",),
        )
        await insert_adresse(session, "BAN-C1", -9.9995, 40.0005)
        query = box(-10.0, 40.0, 0.001, 0.001)

        assert (
            await repository.fetch_linked_address_rows(session, ["RNB-UNKNOWN"], query)
            == []
        )
        assert await repository.fetch_linked_address_rows(session, [], query) == []


# --------------------------------------------------------------------------- #
# Health canaries and the startup guard
# --------------------------------------------------------------------------- #


class TestProbes:
    """The startup guard and the two health probes."""

    async def test_referentiel_has_data_follows_the_table(self, integration_db_session):
        """GIVEN an empty referentiel_rnb, then one row in it
        WHEN the health probe asks whether the dataset is loaded
        THEN it answers False, then True."""
        assert await repository.referentiel_has_data(integration_db_session) is False

        await insert_rnb(integration_db_session, "RNB-ANY", None, -1.0, 47.0)

        assert await repository.referentiel_has_data(integration_db_session) is True

    async def test_the_guard_probes_the_three_tables_at_once(
        self, integration_db_session
    ):
        """GIVEN rows in two of the three tables
        WHEN the startup guard probes them
        THEN each table is reported separately, the empty one included.

        One row in one table is not a loaded dataset: an empty
        ``referentiel_parcelle`` answers 422 to every site creation, so
        the guard has to see it."""
        assert await repository.referentiel_tables_loaded(integration_db_session) == {
            "rnb": False,
            "adresse": False,
            "parcelle": False,
        }

        await insert_rnb(integration_db_session, "RNB-ANY", None, -1.0, 47.0)
        await insert_adresse(integration_db_session, "BAN-ANY", -1.0, 47.0)

        assert await repository.referentiel_tables_loaded(integration_db_session) == {
            "rnb": True,
            "adresse": True,
            # An empty parcelle table answers 422 to every site creation: the
            # guard has to see it.
            "parcelle": False,
        }

    async def test_referentiel_adresse_has_data_follows_the_table(
        self, integration_db_session
    ):
        """GIVEN an empty referentiel_adresse, then one row in it
        WHEN the health probe asks whether the dataset is loaded
        THEN it answers False, then True.

        No canary: a sample dataset holds no specific row."""
        assert (
            await repository.referentiel_adresse_has_data(integration_db_session)
            is False
        )

        await insert_adresse(integration_db_session, "BAN-ANY", -1.0, 47.0)

        assert (
            await repository.referentiel_adresse_has_data(integration_db_session)
            is True
        )


class TestTheQueryBudget:
    """``statement_timeout`` bounds one query, and only for its duration."""

    async def test_the_previous_budget_is_restored(self, integration_db_session):
        """GIVEN a session whose statement_timeout is known
        WHEN a repository query runs
        THEN the previous value is back afterwards, so the caller's own
        queries on that session keep theirs."""

        async def budget() -> str:
            return (
                await integration_db_session.execute(
                    text("SELECT current_setting('statement_timeout')")
                )
            ).scalar_one()

        before = await budget()

        # Any repository call sets a budget for its own query...
        await repository.fetch_rnb_rows(integration_db_session, ["RNB-NONE"])

        # ... and puts back exactly what it found, so the caller's own queries
        # (they share this session) keep theirs.
        assert await budget() == before

    async def test_a_failed_query_does_not_leak_its_budget(
        self, integration_db_session
    ):
        """GIVEN a query that fails
        WHEN the repository runs it
        THEN the 503 is raised and the caller's statement_timeout is
        unchanged: the savepoint that discarded the failure discarded
        ``SET LOCAL`` with it."""

        async def budget() -> str:
            return (
                await integration_db_session.execute(
                    text("SELECT current_setting('statement_timeout')")
                )
            ).scalar_one()

        before = await budget()

        with pytest.raises(ReferentielUnavailableError):
            await repository._fetch_all(
                integration_db_session,
                text("SELECT 1/0"),
                {},
                operation="boom",
            )

        assert await budget() == before


class TestTheTransactionScope:
    """A failed referentiel read leaves the caller's transaction usable.

    A read rides the caller's session, the same one it writes on: without a
    savepoint, PostgreSQL aborts that transaction for the whole request (25P02),
    which is what the callers that tolerate a failed referentiel read (an import
    warning, the suggestion endpoint's nearby search) cannot survive.
    """

    async def test_a_failed_read_keeps_the_callers_writes(self, integration_db_session):
        """GIVEN a row written in the caller's uncommitted transaction
        WHEN a referentiel read fails
        THEN the write is still there, uncommitted and readable."""
        await insert_rnb(integration_db_session, "RNB-BEFORE", None, -1.0, 47.0)

        with pytest.raises(ReferentielUnavailableError):
            await repository._fetch_all(
                integration_db_session, text("SELECT 1/0"), {}, operation="boom"
            )

        rows = await repository.fetch_rnb_rows(integration_db_session, ["RNB-BEFORE"])
        assert [row["rnb_id"] for row in rows] == ["RNB-BEFORE"]

    async def test_the_transaction_is_still_writable_after_a_failure(
        self, integration_db_session
    ):
        """GIVEN a referentiel read that failed
        WHEN the caller writes again
        THEN the write lands: the transaction was not aborted."""
        with pytest.raises(ReferentielUnavailableError):
            await repository._fetch_all(
                integration_db_session,
                text("SELECT 1/0"),
                {},
                operation="boom",
            )

        await insert_rnb(integration_db_session, "RNB-AFTER", None, 1.0, 47.0)

        rows = await repository.fetch_rnb_rows(integration_db_session, ["RNB-AFTER"])
        assert [row["rnb_id"] for row in rows] == ["RNB-AFTER"]


class TestGeometryPrecision:
    """Coordinates come back with the digits the data team's copy holds.

    ``ST_AsGeoJSON(geom)`` keeps 9 decimals since PostGIS 3.0, while the
    comparison expects the 15 the payload carries. The gap is not cosmetic:
    every stored position and every parcel outline would come back slightly
    different from the one the row holds — enough to make the scheduled sync
    count the address as moved (its tolerance is a micrometre) and to move a
    site's emprise on a recomputation.
    """

    #: A position with 15 significant decimals, as the data team's rows carry it.
    LON = -0.10795685163744
    LAT = 47.25409352063037

    async def test_position_keeps_its_full_precision(self, integration_db_session):
        """GIVEN a BAN address whose position has more decimals than
        ST_AsGeoJSON prints by default
        WHEN it is read back
        THEN the coordinates are unchanged."""
        await insert_adresse(integration_db_session, "BAN-PRECISE", self.LON, self.LAT)

        rows = await repository.fetch_adresse_rows(
            integration_db_session, ["BAN-PRECISE"]
        )

        assert rows[0]["position"]["coordinates"] == [self.LON, self.LAT]

    async def test_rnb_position_keeps_its_full_precision(self, integration_db_session):
        """GIVEN a building whose position has more decimals than
        ST_AsGeoJSON prints by default
        WHEN it is read back
        THEN the coordinates are unchanged."""
        await insert_rnb(
            integration_db_session, "RNB-PRECISE", None, self.LON, self.LAT
        )

        rows = await repository.fetch_rnb_rows(integration_db_session, ["RNB-PRECISE"])

        assert rows[0]["position"]["coordinates"] == [self.LON, self.LAT]

    async def test_the_emprise_keeps_its_full_precision(self, integration_db_session):
        """GIVEN a footprint with more decimals than ST_AsGeoJSON prints by
        default, on a building and on a parcel
        WHEN both are read back
        THEN their coordinates are unchanged."""
        emprise = box(self.LON, self.LAT, 0.0002, 0.000123456789)
        await insert_rnb(
            integration_db_session, "RNB-EMPRISE", emprise, self.LON, self.LAT
        )
        await insert_parcelle(integration_db_session, "REF-EMPRISE", emprise)

        rnb_rows = await repository.fetch_rnb_rows(
            integration_db_session, ["RNB-EMPRISE"]
        )
        parcelle_rows = await repository.fetch_parcelle_rows(
            integration_db_session, ["REF-EMPRISE"]
        )

        # What the database actually stored: the geometry travelled as WKT,
        # and the emprise column is a MULTIPOLYGON.
        stored = MultiPolygon([wkt.loads(emprise.wkt)])
        expected = json.loads(json.dumps(stored.__geo_interface__))["coordinates"]
        assert rnb_rows[0]["emprise"]["coordinates"] == expected
        assert parcelle_rows[0]["emprise"]["coordinates"] == expected

    async def test_a_read_does_not_flush_the_callers_pending_writes(
        self, integration_db_session
    ):
        """GIVEN a pending, unflushed insert in the caller's session
        WHEN a referentiel read runs
        THEN the insert is still pending and nothing was written.

        ``Session.begin_nested()`` flushes the session before emitting its
        ``SAVEPOINT``: the caller's unflushed INSERTs would land in the
        middle of a read, with their write locks, and one of them
        failing would be reported as an unavailable referentiel. The
        savepoint is therefore taken on the connection."""
        integration_db_session.add(
            Adresse(
                cle_interop_ban="BAN-PENDING",
                numero=1,
                nom_voie="Rue",
                code_postal="75001",
                code_insee="75056",
                nom_commune="Paris",
                position=None,
            )
        )

        await repository.fetch_rnb_rows(integration_db_session, ["RNB-NONE"])

        assert [pending.cle_interop_ban for pending in integration_db_session.new] == [
            "BAN-PENDING"
        ]
        # Counted on the connection, not with ``session.execute``: since
        # SQLAlchemy 2.1 every session execution autoflushes, raw SQL included,
        # so the probe itself would write the row it is looking for.
        connection = await integration_db_session.connection()
        stored = (
            await connection.execute(
                text(
                    "SELECT count(*) FROM adresse WHERE cle_interop_ban = 'BAN-PENDING'"
                )
            )
        ).scalar_one()
        assert stored == 0
