"""Parity between the recorded referentiels API answers and the SQL port.

The answers of the referentiels API were recorded for a fixed set of ids,
references, emprises and radii (``tests/data/referentiel_snapshots/``) precisely
so that the SQL can be compared with something better than an opinion: it must
return the same rows, in the same order, with the same values.

The dataset is rebuilt from the snapshots themselves — the rows those answers
describe, with their geometries — in the empty ``referentiel_*`` tables of the
integration database. Each case is then replayed through
:mod:`app.services.referentiel_repository` and compared field by field with the
recorded body:

- coordinates are compared as geometries (PostGIS and shapely do not print the
  same digits), distances with a micrometre tolerance;
- the ``crs`` member PostgREST adds to every GeoJSON is ignored: it is a
  serialisation detail of the API, not data.

**What this proves, and what it does not.** It is a *shape and ranking* parity
test: the SQL returns the same rows, in the same order, with the same values as
the API did. Because the dataset is built from the answers, it cannot detect a
row the API would have dropped — deleting the displayable predicate, the
``LIMIT`` or the area ratio would leave it green (every seeded address is
labelled, the recorded sets are below their limits, and only the two buildings
that already passed are seeded). The *semantics* are pinned against a synthetic
dataset in ``tests/integration/db/test_referentiel_repository.py``, which is
where the ratio boundaries, the union, the predicate-before-limit, both axes of
the GiST prefilter and the tie-break live.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import referentiel_repository as repository


SNAPSHOT_DIR = Path(__file__).resolve().parents[2] / "data" / "referentiel_snapshots"

#: Two coordinates closer than this are the same point, in degrees. The SQL
#: prints 15 decimals like PostgREST does, so the slack only has to absorb the
#: last bit of the text serialisation (~1e-15); a geometry rounded to 9
#: decimals — the default of a one-argument ``ST_AsGeoJSON`` — is off by up to
#: 5e-10 and stays out.
GEOMETRY_TOLERANCE = 1e-12

#: Distances are compared in metres: the API printed 8 decimals.
DISTANCE_TOLERANCE = 1e-5

#: Fields compared verbatim on an address row.
ADDRESS_FIELDS = (
    "cle_interop_ban",
    "numero",
    "rep",
    "nom_voie",
    "code_postal",
    "code_insee",
    "nom_commune",
    "nom_ld",
)


def snapshot(name: str) -> dict[str, Any]:
    """One recorded API exchange (request, status, headers, body)."""
    with (SNAPSHOT_DIR / f"{name}.json").open() as handle:
        return json.load(handle)


def geometry(geojson: dict[str, Any] | None) -> BaseGeometry | None:
    """The shapely geometry of a recorded GeoJSON, ``crs`` member ignored."""
    if geojson is None:
        return None
    return shapely_shape(
        {"type": geojson["type"], "coordinates": geojson["coordinates"]}
    )


def assert_same_geometry(
    actual: dict[str, Any] | None, expected: dict[str, Any] | None
):
    if expected is None:
        assert actual is None
        return
    assert actual is not None
    assert geometry(actual).equals_exact(geometry(expected), GEOMETRY_TOLERANCE)


async def insert_rnb(
    session: AsyncSession, row: dict[str, Any], cle_interop_ban: list[str]
) -> None:
    await session.execute(
        text(
            "INSERT INTO referentiel_rnb"
            " (rnb_id, emprise, position, cle_interop_ban, hauteur)"
            " VALUES (:rnb_id,"
            "  ST_Multi(ST_GeomFromGeoJSON(:emprise)),"
            "  ST_GeomFromGeoJSON(:position),"
            "  CAST(:keys AS text[]), :hauteur)"
        ),
        {
            "rnb_id": row["rnb_id"],
            "emprise": json.dumps(row["emprise"]) if row.get("emprise") else None,
            "position": json.dumps(row["position"]),
            "keys": cle_interop_ban,
            "hauteur": row.get("hauteur"),
        },
    )


async def insert_adresse(session: AsyncSession, row: dict[str, Any]) -> None:
    await session.execute(
        text(
            "INSERT INTO referentiel_adresse"
            " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
            "  nom_commune, nom_ld, position)"
            " VALUES (:cle_interop_ban, :numero, :rep, :nom_voie, :code_postal,"
            "  :code_insee, :nom_commune, :nom_ld, ST_GeomFromGeoJSON(:position))"
        ),
        {
            **{field: row.get(field) for field in ADDRESS_FIELDS},
            "position": json.dumps(row["position"]) if row.get("position") else None,
        },
    )


def _address_row_from_linked(linked: dict[str, Any]) -> dict[str, Any]:
    """The address half of a ``linked_addresses`` row, as a table row would be.

    The RPC returns the fields flat plus ``lon``/``lat`` instead of a position.
    """
    return {
        **{field: linked.get(field) for field in ADDRESS_FIELDS},
        "position": {"type": "Point", "coordinates": [linked["lon"], linked["lat"]]},
    }


def _address_row_from_around(around: dict[str, Any]) -> dict[str, Any]:
    return {
        **{field: around.get(field) for field in ADDRESS_FIELDS},
        "position": {"type": "Point", "coordinates": [around["lon"], around["lat"]]},
    }


@pytest.fixture
async def parity_dataset(integration_db_session: AsyncSession) -> AsyncSession:
    """Rebuild the recorded dataset in the (otherwise empty) referentiel tables."""
    rnb_rows = snapshot("rnb_by_id")["body"]
    linked_rows = snapshot("rpc_linked_addresses")["body"]
    around_rows = snapshot("rpc_addresses_around")["body"]
    adresse_rows = snapshot("adresse_by_key")["body"]
    parcelle_rows = snapshot("parcelle_by_reference")["body"]

    for row in rnb_rows:
        await insert_rnb(integration_db_session, row, row["cle_interop_ban"])

    # One address row per key, whichever answer it came from. The three sources
    # must agree: they describe the same BAN rows.
    addresses: dict[str, dict[str, Any]] = {}
    for candidate in [
        *(row for row in adresse_rows),
        *(_address_row_from_linked(row) for row in linked_rows),
        *(_address_row_from_around(row) for row in around_rows),
    ]:
        key = candidate["cle_interop_ban"]
        known = addresses.setdefault(key, candidate)
        assert (known["numero"], known["nom_voie"]) == (
            candidate["numero"],
            candidate["nom_voie"],
        ), f"the snapshots disagree about {key}"

    for row in addresses.values():
        await insert_adresse(integration_db_session, row)

    for row in parcelle_rows:
        await integration_db_session.execute(
            text(
                "INSERT INTO referentiel_parcelle"
                " (reference_cadastrale, emprise)"
                " VALUES (:reference, ST_Multi(ST_GeomFromGeoJSON(:emprise)))"
            ),
            {
                "reference": row["reference_cadastrale"],
                "emprise": json.dumps(row["emprise"]) if row.get("emprise") else None,
            },
        )

    return integration_db_session


class TestRnbById:
    """``GET /rnb?rnb_id=in.(…)`` → :func:`fetch_rnb_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded API answer to a by-id building lookup
        WHEN the same ids are read from the tables
        THEN the same buildings come back, with the same keys, heights
        and geometries."""
        case = snapshot("rnb_by_id")
        ids = case["params"]["rnb_id"].removeprefix("in.(").removesuffix(")").split(",")

        rows = await repository.fetch_rnb_rows(
            parity_dataset, [i.strip('"') for i in ids]
        )

        expected = case["body"]
        assert [row["rnb_id"] for row in rows] == [row["rnb_id"] for row in expected]
        for actual, wanted in zip(rows, expected):
            assert actual["cle_interop_ban"] == wanted["cle_interop_ban"]
            assert actual["hauteur"] == wanted["hauteur"]
            assert_same_geometry(actual["position"], wanted["position"])
            assert_same_geometry(actual["emprise"], wanted["emprise"])


class TestAdresseByKey:
    """``GET /adresse?cle_interop_ban=in.(…)`` → :func:`fetch_adresse_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded API answer to a by-key address lookup
        WHEN the same keys are read from the tables
        THEN every label field and every position match."""
        case = snapshot("adresse_by_key")
        keys = [
            key.strip('"')
            for key in case["params"]["cle_interop_ban"]
            .removeprefix("in.(")
            .removesuffix(")")
            .split(",")
        ]

        rows = await repository.fetch_adresse_rows(parity_dataset, keys)

        assert {row["cle_interop_ban"]: row for row in rows}.keys() == set(keys)
        expected = {row["cle_interop_ban"]: row for row in case["body"]}
        for row in rows:
            wanted = expected[row["cle_interop_ban"]]
            for field in ADDRESS_FIELDS:
                assert row[field] == wanted[field], (row["cle_interop_ban"], field)
            assert_same_geometry(row["position"], wanted["position"])


class TestParcelleByReference:
    """``GET /parcelle?reference_cadastrale=in.(…)`` → :func:`fetch_parcelle_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded API answer to a by-reference parcel lookup
        WHEN the same references are read from the tables
        THEN the same outlines come back, in reference order."""
        case = snapshot("parcelle_by_reference")
        references = [
            key.strip('"')
            for key in case["params"]["reference_cadastrale"]
            .removeprefix("in.(")
            .removesuffix(")")
            .split(",")
        ]

        rows = await repository.fetch_parcelle_rows(parity_dataset, references)

        expected = {row["reference_cadastrale"]: row for row in case["body"]}
        assert [row["reference_cadastrale"] for row in rows] == sorted(expected)
        for row in rows:
            assert_same_geometry(
                row["emprise"], expected[row["reference_cadastrale"]]["emprise"]
            )


class TestLinkedAddresses:
    """``POST /rpc/linked_addresses`` → :func:`fetch_linked_address_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded linked_addresses RPC exchange
        WHEN the SQL query replays it
        THEN the same rows, in the same order, carry the same values."""
        case = snapshot("rpc_linked_addresses")
        payload = case["json"]

        rows = await repository.fetch_linked_address_rows(
            parity_dataset,
            payload["p_rnb_ids"],
            geometry(payload["p_geom"]),
        )

        expected = case["body"]
        assert len(rows) == len(expected)
        for actual, wanted in zip(rows, expected):
            assert actual["rnb_id"] == wanted["rnb_id"]
            for field in ADDRESS_FIELDS:
                assert actual[field] == wanted[field], (
                    wanted["cle_interop_ban"],
                    field,
                )
            assert actual["lon"] == pytest.approx(wanted["lon"], abs=GEOMETRY_TOLERANCE)
            assert actual["lat"] == pytest.approx(wanted["lat"], abs=GEOMETRY_TOLERANCE)
            assert actual["distance_m"] == pytest.approx(
                wanted["distance_m"], abs=DISTANCE_TOLERANCE
            )


class TestAddressesAround:
    """``POST /rpc/addresses_around`` → :func:`fetch_addresses_around_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded addresses_around RPC exchange
        WHEN the SQL query replays it
        THEN the same suggestions come back in the same order."""
        case = snapshot("rpc_addresses_around")
        payload = case["json"]

        rows = await repository.fetch_addresses_around_rows(
            parity_dataset,
            geometry(payload["p_geom"]),
            payload["p_rayon_m"],
            payload["p_limit"],
            payload["p_exclude_keys"],
        )

        expected = case["body"]
        # Order is part of the contract: it is what makes the truncation by
        # the limit reproducible.
        assert [row["cle_interop_ban"] for row in rows] == [
            row["cle_interop_ban"] for row in expected
        ]
        for actual, wanted in zip(rows, expected):
            for field in ADDRESS_FIELDS:
                assert actual[field] == wanted[field], (
                    wanted["cle_interop_ban"],
                    field,
                )
            assert actual["lon"] == pytest.approx(wanted["lon"], abs=GEOMETRY_TOLERANCE)
            assert actual["lat"] == pytest.approx(wanted["lat"], abs=GEOMETRY_TOLERANCE)
            assert actual["distance_m"] == pytest.approx(
                wanted["distance_m"], abs=DISTANCE_TOLERANCE
            )

    async def test_the_exclusions_remove_the_tier_one_keys(
        self, parity_dataset: AsyncSession
    ):
        """GIVEN the recorded exchange and two keys the tier-one search returned
        WHEN the nearby query excludes them
        THEN they are gone from the answer, which loses exactly two rows."""
        case = snapshot("rpc_addresses_around")
        payload = case["json"]
        excluded = ["49328_68c08e_00144", "49328_9vluut_00144"]

        rows = await repository.fetch_addresses_around_rows(
            parity_dataset,
            geometry(payload["p_geom"]),
            payload["p_rayon_m"],
            payload["p_limit"],
            excluded,
        )

        assert not {row["cle_interop_ban"] for row in rows} & set(excluded)
        assert len(rows) == len(case["body"]) - len(excluded)


class TestRnbsForEmprise:
    """``POST /rpc/rnbs_for_emprise`` → :func:`fetch_rnbs_for_emprise_rows`."""

    async def test_answers_like_the_api(self, parity_dataset: AsyncSession):
        """GIVEN the recorded rnbs_for_emprise exchange, with its own ratio
        WHEN the SQL query replays it
        THEN the same buildings come back, ranked in the same order."""
        # The recorded request carries its own ratio (0.5), kept as is: the
        # parity is on the answer to one and the same query.
        case = snapshot("rpc_rnbs_for_emprise")
        payload = case["json"]

        rows = await repository.fetch_rnbs_for_emprise_rows(
            parity_dataset,
            geometry(payload["p_geom"]),
            payload["p_ratio"],
            payload["p_limit"],
        )

        expected = case["body"]
        assert [row["rnb_id"] for row in rows] == [row["rnb_id"] for row in expected]
        for actual, wanted in zip(rows, expected):
            assert actual["cle_interop_ban"] == wanted["cle_interop_ban"]
            # Ranked by distance to the centroid of the query geometry.
            assert actual["lon"] == pytest.approx(wanted["lon"], abs=GEOMETRY_TOLERANCE)
            assert actual["lat"] == pytest.approx(wanted["lat"], abs=GEOMETRY_TOLERANCE)
