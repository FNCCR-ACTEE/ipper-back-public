"""Build and load a sample of the geographic reference tables.

The full ``referentiel_*`` dataset (RNB buildings, BAN addresses, cadastral
parcels) is tens of gigabytes, so every environment that does not need all of
it — local development, develop, the review applications — runs on a *sample*
instead. The sample has two parts:

* **the closure**: every parcel, building and address the application already
  points at (``site_parcelle.reference_cadastrale``, ``batiment_rnb.rnb_id``,
  and the app-owned ``adresse`` cache). Exact, cheap, and what makes editing an
  existing site work everywhere;
* **a bounded geography**: the territory of the organismes publics the users
  have rights on — their ``emprise``, or the communes of their sites when it is
  not filled — taken whole and added one at a time, most-used first, until a
  size cap is reached, so that *creating* a site nearby works too. A buffer
  around the existing sites is not affordable (2 km would cover 9.18 M km²,
  ≈ 12 TB), a département is several GB, and a commune is ≈ 20-25 MB at urban
  density. A **GeoJSON filter** (:func:`parse_geojson`, :func:`read_geojson`)
  replaces that capped geography with one drawn area — a region, a
  département, a hand-drawn polygon — and takes *everything it covers*,
  without a cap: it is the approach of an environment that wants a whole
  territory and accepts its size.

:func:`refresh_sample` chains the three steps of a refresh; each is also
usable on its own:

* :func:`export_keys` runs on a golden **application** database and returns the
  keys the application references, plus the geography to take whole, ordered by
  the ranking it is asked for;
* :func:`build_sample` runs against a full **referentiel** source — the data
  team's ``referentiel`` schema, or the merged ``public.referentiel_*`` tables
  of an environment that already holds everything — and produces a ``pg_dump``
  artifact of that selection plus the ``coverage.json`` that describes it;
* :func:`load_sample` restores an artifact into ``public.referentiel_*``
  through a shadow schema, building the canonical primary keys, indexes and
  column comments on the way, and swapping the tables in one short
  transaction.

A refresh that loads refuses an environment serving the full dataset
(:func:`check_load_environment`): the swap drops the current tables, and the
environments that run on a sample are the only ones it may do that in.

:func:`materialize_fixtures` derives a dataset from the rows the application
fixtures loaded, for a local environment that has no full source at all: the
committed dev dump carries no referentiel data, so the rows are built from the
app (real keys, so edition and creation both work).

:func:`materialize_dataset` loads the dataset committed with the code
(``app/fixtures/referentiel/dataset.json``) instead of deriving one: a small
area holding the buildings, addresses and parcels the front-end end-to-end
tests reference by their keys. It is the dataset of an environment that has no
source to cut a sample from and needs the same rows every run.

The work is done with psycopg rather than the ORM: these are operational,
build-time volumes (millions of keys, batched inserts) and none of it is a
request-scoped query.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Literal

from psycopg import Connection, connect, sql
from pydantic import ValidationError
from shapely import union_all
from shapely.errors import ShapelyError
from shapely.geometry import (
    mapping,
    shape as shapely_shape,
)
from shapely.validation import explain_validity
from sqlalchemy.engine import URL, make_url

from app.constants.geo import SRID_WGS_84
from app.core.settings import PROJECT_ROOT, get_settings
from app.db.base import ReferentielBase

# imported for their side effect: the three models register their tables in
# ``ReferentielBase.metadata``, which is where the canonical column comments of
# a load come from
from app.models import referentiel as _referentiel_models  # noqa: F401


#: Schema the builders materialise into, and the one the loader restores into.
#: It is ours and transient: the data team's legacy ``referentiel`` schema is
#: read when it is the source, but never created, written or dropped here (a
#: builder running against their database must not touch it). Only a schema
#: whose name starts with ``referentiel_`` is accepted, and ``referentiel``
#: itself is not one of them: that allowlist is what :func:`check_work_schema`
#: enforces everywhere a schema is dropped.
WORK_SCHEMA = "referentiel_sample"

WORK_SCHEMA_PREFIX = "referentiel_"

#: Ceiling of the *spare* geography (the areas), not of the whole sample: the
#: closure is a floor nobody can remove, and it already weighs 1.0-1.6 GB on
#: disk, so 1 GB of spare data keeps the whole sample around 2.6 GB.
DEFAULT_SPARE_CAP_BYTES = 1024**3

#: Environments that run on a sample, and therefore the only ones a refresh may
#: load into: the ADEME environments serve the full dataset to real users, where
#: a sample would silently shrink what the spatial queries answer. Deliberately
#: a list of names and not "everything but the ADEME ones": an environment added
#: later has to be written here before it can be replaced.
SAMPLE_ENVIRONMENTS = frozenset({"local", "ci", "develop", "staging", "e2e", "review"})

#: The three tables of the sample, in the order the loader promotes them.
REFERENTIEL_TABLES = ("rnb", "adresse", "parcelle")

#: Canonical names of everything the loader builds after the restore:
#: ``pg_restore --section=pre-data --section=data`` brings no index and no
#: primary-key constraint, so skipping one here means losing it — and the GIN
#: index is compared by ``alembic check``. Built in this order: primary keys,
#: then GiST indexes, then the GIN one.
PRIMARY_KEYS = {
    "rnb": ("referentiel_rnb_pkey", "rnb_id"),
    "adresse": ("referentiel_adresse_pkey", "cle_interop_ban"),
    "parcelle": ("referentiel_parcelle_pkey", "reference_cadastrale"),
}

#: ``(table, canonical name, method, column, name in the data team's schema)``.
#: The fifth field is dropped by the loader too, so a dump restored with its own
#: indexes cannot leave a production name behind next to the canonical one
#: (``alembic check`` compares neither the primary-key names nor the GiST ones,
#: so nothing else would notice).
INDEXES = (
    ("rnb", "idx_referentiel_rnb_emprise", "gist", "emprise", "idx_rnb_emprise"),
    ("rnb", "idx_referentiel_rnb_position", "gist", "position", "idx_rnb_position"),
    (
        "adresse",
        "idx_referentiel_adresse_position",
        "gist",
        "position",
        "idx_adresses_ban_position",
    ),
    (
        "parcelle",
        "idx_referentiel_parcelle_emprise",
        "gist",
        "emprise",
        "idx_parcelle_emprise",
    ),
    (
        "rnb",
        "idx_referentiel_rnb_cle_interop_ban",
        "gin",
        "cle_interop_ban",
        "idx_rnb_cle_interop_ban",
    ),
)

#: Temporary key table of each referentiel table: (table, column, column type).
#: The column types copy the source ones — ``varchar`` and not ``text``,
#: otherwise ``adresse.cle_interop_ban`` (varchar) compared with a text key
#: would not use its primary-key index.
KEY_TABLES = {
    "parcelle": ("sample_key_parcelle", "reference_cadastrale", "varchar(255)"),
    "rnb": ("sample_key_rnb", "rnb_id", "varchar"),
    "adresse": ("sample_key_adresse", "cle_interop_ban", "varchar(30)"),
}

#: Table aliases of the measurement queries, one per table.
ALIASES = {"rnb": "r", "adresse": "a", "parcelle": "p"}

#: psycopg pipelines ``executemany``: a million keys go in through the key
#: tables in a few seconds, without materialising one huge statement.
KEY_BATCH = 10_000

#: Radius of the synthetic parcel and building footprints of the local
#: dataset: they are drawn around the site address, the real outline is not in
#: the dev dump. 40 m is the order of magnitude of an urban parcel.
FIXTURE_FOOTPRINT_METRES = 40

_SCHEME_RE = re.compile(r"^postgresql\+\w+://")


class ReferentielSampleError(RuntimeError):
    """A sample cannot be built or loaded: the message says what to fix."""


def _notify(on_progress: Callable[[str], None] | None, message: str) -> None:
    if on_progress is not None:
        on_progress(message)


def human_size(size_bytes: int) -> str:
    """A byte count as ``12.3 MiB``, for the logs of the CLI.

    Binary units, like the MiB cap of ``refresh --cap-mb``: a "1 GB" that means
    1 GiB is exactly the kind of quiet mismatch the budget cannot afford.
    """
    value = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def check_work_schema(schema: str) -> str:
    """Refuse any schema this module does not own, and return it.

    The builders drop the schema they work in; an allowlist (and not a list of
    forbidden names, which can never be complete) is what keeps that drop away
    from ``public``, from the data team's ``referentiel`` schema, and from the
    PostGIS ``topology``/``tiger`` schemas.
    """
    if not schema.startswith(WORK_SCHEMA_PREFIX) or schema == WORK_SCHEMA_PREFIX:
        raise ReferentielSampleError(
            f"refusing to work in schema {schema!r}: only a {WORK_SCHEMA_PREFIX}*"
            " schema is ours to drop"
        )
    return schema


def dump_label(counts: dict[str, int]) -> str:
    """``rnb 2, adresse 9, parcelle 7``: the counts, for a log line."""
    return ", ".join(f"{name} {count}" for name, count in counts.items())


def database_label(database_url: str) -> str:
    """``host/database`` of a URL, for the logs: never the credentials."""
    url = make_url(database_url)
    return f"{url.host}/{url.database}"


def environment_name() -> str | None:
    """The ``ENVIRONMENT`` this process declares, or ``None`` when it declares none.

    A refresh that names both of its databases runs from anywhere, without the
    ``.env`` of an IPPER environment: the environment is then undeclared, and the
    confirmation the CLI asks for is the only guard left. A value the settings
    refuse is *declared*, though — a typo, or a name this code does not know yet
    — so it is returned as it stands, and the allowlist refuses it instead of
    taking it for an absent one.
    """
    try:
        return get_settings().environment
    except ValidationError as error:
        return _declared_environment(error)


def _declared_environment(error: ValidationError) -> str | None:
    """The ``ENVIRONMENT`` value the settings refused, when they refused one."""
    for detail in error.errors():
        if detail["loc"] == ("environment",) and detail["type"] != "missing":
            return str(detail["input"])
    return None


def check_load_environment(database_url: str, environment: str | None = None) -> None:
    """Refuse to load into an environment that does not run on a sample.

    The target of a load is either the ``DATABASE_*`` of ``.env`` or a URL given
    on the command line, and the swap that ends it drops ``public.referentiel_*``
    before moving the new tables in: an environment serving the full dataset
    must not be reachable that way, so the environments that do are refused
    before anything is built.
    """
    name = environment_name() if environment is None else environment
    if name is not None and name not in SAMPLE_ENVIRONMENTS:
        raise ReferentielSampleError(
            f"refusing to replace public.referentiel_* of {database_label(database_url)}:"
            f" ENVIRONMENT={name} does not run on a sample (only"
            f" {', '.join(sorted(SAMPLE_ENVIRONMENTS))} do)"
        )


def libpq_url(database_url: str) -> str:
    """Strip the SQLAlchemy driver suffix: libpq tools need a ``postgresql://``.

    The settings expose ``postgresql+psycopg://…``; ``psycopg.connect``,
    ``pg_dump`` and ``pg_restore`` all understand the plain libpq URL only.
    """
    return _SCHEME_RE.sub("postgresql://", database_url)


def open_connection(database_url: str) -> Connection:
    """Open a connection to the database the command works on."""
    return connect(libpq_url(database_url))


# ---------------------------------------------------------------------------
# Keys — what the app references, plus the geography to take whole
# ---------------------------------------------------------------------------


#: How the spare geography is chosen when the keys are exported: the territory
#: of the organismes publics the users have rights on (``ops``), or everything a
#: drawn GeoJSON area covers (``geojson``).
RANK_BY_OPS = "ops"
RANK_BY_GEOJSON = "geojson"
RANK_BY_CHOICES = (RANK_BY_OPS, RANK_BY_GEOJSON)

#: The three kinds of area a sample can take whole. A ``commune`` is taken
#: exactly: every address of the INSEE code, plus the parcels and buildings of
#: its box. An ``emprise`` is an organisme public's territory, which carries no
#: INSEE code: its addresses are taken spatially, like its parcels and
#: buildings, inside its box. A ``geojson`` area is a polygon drawn by hand or
#: exported from a GIS: its three tables are selected *spatially against the
#: polygon itself*, not against its box, and it is the only geography taken
#: without a cap.
COMMUNE_AREA = "commune"
EMPRISE_AREA = "emprise"
GEOJSON_AREA = "geojson"

#: The kinds of area whose parcels and buildings are selected with a box
#: comparison: everything that is not a drawn polygon.
BOXED_AREA_KINDS = (COMMUNE_AREA, EMPRISE_AREA)


@dataclass(frozen=True)
class AreaRank:
    """One part of the geography to take whole, before it is measured.

    A ``commune`` area carries its ``code_insee``, and its addresses are taken
    exactly by that code; its ``bbox`` is unknown until the source is read,
    because it is the box of the commune's addresses. An ``emprise`` area is the
    territory of an OP and carries no code: its ``bbox`` comes from the OP, and
    its addresses are taken spatially. ``users`` is how many active users hold a
    right on the OP, ``sites`` how many of its sites are in the area.

    A ``geojson`` area carries its polygon in ``geometry``: its three tables are
    matched against that polygon, and its ``bbox`` — the envelope of the polygon
    — is only there to be published, never to select with.
    """

    kind: Literal["commune", "emprise", "geojson"]
    label: str
    code_insee: str | None
    bbox: tuple[float, float, float, float] | None
    sites: int
    users: int = 0
    op_id: str | None = None
    #: The polygon of a ``geojson`` area, as GeoJSON. Excluded from the hash: a
    #: dict cannot be hashed, and nothing hashes an area anyway.
    geometry: dict[str, Any] | None = field(default=None, hash=False)


@dataclass(frozen=True)
class GeoJSONFilter:
    """A GeoJSON area the geography is clipped to: the third approach.

    ``geometry`` is one polygonal geometry (a ``Polygon`` or a
    ``MultiPolygon``), normalised from whatever the caller gave —
    :func:`parse_geojson` accepts a ``Feature``, a ``FeatureCollection``, a
    ``GeometryCollection`` or a bare geometry, and merges the parts of a
    multi-part document into one area. ``bbox`` is its envelope, published in
    ``coverage.json``; the polygon itself is what the selection matches, so an
    awkward region does not drag in what its box contains.

    ``label`` says where the area came from — a file name, or ``inline
    --geojson`` — and ends up in ``keys.json`` and ``coverage.json``.
    """

    label: str
    #: Excluded from the hash, like the polygon of an area: a dict cannot be
    #: hashed, and nothing hashes a filter anyway.
    geometry: dict[str, Any] = field(hash=False)
    bbox: tuple[float, float, float, float]


#: The GeoJSON types a filter can be made of: an area, never a point or a line.
POLYGONAL_TYPES = ("Polygon", "MultiPolygon")

#: The GeoJSON objects whose members are geometries: their parts are collected,
#: checked one by one, then dissolved into the one area of the filter.
_COLLECTION_MEMBERS = {
    "FeatureCollection": "features",
    "GeometryCollection": "geometries",
}


def parse_geojson(payload: Any, *, label: str) -> GeoJSONFilter:
    """Read a GeoJSON payload into the single polygonal area it stands for.

    Everything a GIS exports is accepted — a ``Feature``, a
    ``FeatureCollection`` of polygons, a ``GeometryCollection``, a bare
    ``Polygon``/``MultiPolygon`` — and reduced to one ``Polygon`` or
    ``MultiPolygon``: the filter is one area, and its parts are matched by the
    same predicates anyway.

    The parts are **dissolved** (a union), not concatenated: a region exported
    as its départements, or a file that repeats an area, would otherwise be a
    ``MultiPolygon`` whose members share their edges — invalid for OGC, so the
    filter would be refused for a defect it does not have. Dissolving also
    merges the overlapping features a nested export produces, and keeps the
    holes.

    Three things are refused here rather than at the first SQL statement, which
    would only say ``TopologyException`` or select nothing in silence: a
    non-polygonal document (a point, a line, an empty collection), an invalid
    polygon (a self-intersecting ring), and coordinates outside the WGS84
    domain — a Lambert-93 export, whose ``x`` in metres lands nowhere near a
    longitude. Coordinates are read as WGS84, like everything the app stores
    (RFC 7946 makes it the only allowed CRS).
    """
    parts = _geojson_parts(payload, label=label)
    try:
        shapes = [shapely_shape(part) for part in parts]
    except (ShapelyError, TypeError, ValueError) as error:
        raise ReferentielSampleError(
            f"{label} is not a readable GeoJSON geometry: {error}"
        ) from error
    for shaped in shapes:
        _check_polygon(shaped, label=label)
    try:
        dissolved = union_all(shapes)
    except (ShapelyError, TypeError, ValueError) as error:
        raise ReferentielSampleError(
            f"{label} cannot be dissolved into one area: {error}"
        ) from error
    if dissolved.is_empty:
        raise ReferentielSampleError(
            f"{label} dissolves to nothing: there is no area to take"
        )
    if not dissolved.is_valid:  # pragma: no cover - valid inputs union valid
        raise ReferentielSampleError(
            f"{label} does not dissolve into a valid area"
            f" ({explain_validity(dissolved)})"
        )
    bbox = tuple(float(corner) for corner in dissolved.bounds)
    if not (-180 <= bbox[0] and bbox[2] <= 180 and -90 <= bbox[1] and bbox[3] <= 90):
        raise ReferentielSampleError(
            f"{label} spans {bbox}, which is outside the WGS84 longitudes and"
            " latitudes the app stores: export the filter in EPSG:4326 (a"
            " Lambert-93 export is in metres), and check the order of the"
            " coordinates (longitude, latitude)"
        )
    return GeoJSONFilter(
        label=label,
        # through JSON and back: ``mapping`` yields tuples, and the geometry is
        # written to keys.json and published in coverage.json, where it has to
        # compare equal to what a reader parses again
        geometry=json.loads(json.dumps(mapping(dissolved))),
        bbox=(bbox[0], bbox[1], bbox[2], bbox[3]),
    )


def _check_polygon(shaped: Any, *, label: str) -> None:
    """Refuse one part of the filter that could not be selected with.

    The parts are checked *before* the union: GEOS would either refuse the
    union with a bare ``TopologyException`` or silently keep an invalid part,
    and neither says which file is wrong or why.
    """
    if shaped.is_empty:
        raise ReferentielSampleError(f"{label} holds an empty polygon")
    if not shaped.is_valid:
        # an invalid ring does not raise in GEOS: it makes every later
        # ST_Intersects fail, on the source database, halfway through a build
        raise ReferentielSampleError(
            f"{label} holds an invalid polygon ({explain_validity(shaped)}):"
            " repair it (QGIS, ST_MakeValid) before building the sample"
        )


def read_geojson(path: Path) -> GeoJSONFilter:
    """Read a GeoJSON filter from a file (``.gz`` accepted: a region is 50 kB)."""
    if not path.exists():
        raise ReferentielSampleError(
            f"{path} does not exist: check the file named by --geojson-file"
        )
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                text = handle.read()
        else:
            text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        # a truncated .gz, a binary file, a permission problem: the file is the
        # thing to fix, and its name is what the message has to carry
        raise ReferentielSampleError(
            f"{path} cannot be read as JSON: {error}"
        ) from error
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise ReferentielSampleError(f"{path} is not valid JSON: {error}") from error
    return parse_geojson(payload, label=path.name)


def geojson_area(geojson_filter: GeoJSONFilter) -> AreaRank:
    """The geography a filter stands for: one ``geojson`` area, taken whole."""
    return AreaRank(
        kind=GEOJSON_AREA,
        label=geojson_filter.label,
        code_insee=None,
        bbox=geojson_filter.bbox,
        sites=0,
        geometry=geojson_filter.geometry,
    )


def _geojson_parts(payload: Any, *, label: str) -> list[dict[str, Any]]:
    """Every polygonal geometry a GeoJSON document carries, in order.

    A ``FeatureCollection`` (or a ``GeometryCollection``) of polygons is the
    normal export of a region — the mainland and an island, or the départements
    of a region — and the parts are dissolved into one area by
    :func:`parse_geojson`.
    """
    if payload is None:
        raise ReferentielSampleError(
            f"{label} carries no geometry: a sample filter is a polygonal area"
        )
    if not isinstance(payload, dict):
        raise ReferentielSampleError(
            f"{label} is not a GeoJSON document: it parses as a"
            f" {type(payload).__name__}, and a sample filter is an object"
        )
    kind = payload.get("type")
    if kind == "Feature":
        return _geojson_parts(payload.get("geometry"), label=label)
    if kind in _COLLECTION_MEMBERS:
        members = payload.get(_COLLECTION_MEMBERS[kind])
        if members is None:
            # a collection with no member is an empty area, not a malformed one
            members = []
        if not isinstance(members, list):
            raise ReferentielSampleError(
                f"{label} carries a {kind} whose {_COLLECTION_MEMBERS[kind]} is"
                " not a list"
            )
        parts = [
            part for member in members for part in _geojson_parts(member, label=label)
        ]
        if not parts:
            raise ReferentielSampleError(
                f"{label} holds an empty {kind}: there is no area to take"
            )
        return parts
    if kind not in POLYGONAL_TYPES:
        raise ReferentielSampleError(
            f"{label} carries a {kind!r} geometry: a sample filter is a"
            " polygonal area (a Polygon or a MultiPolygon, or a"
            " Feature/FeatureCollection of them)"
        )
    coordinates = payload.get("coordinates")
    if not isinstance(coordinates, list):
        raise ReferentielSampleError(f"{label} carries a {kind} with no coordinates")
    if kind == "Polygon":
        return [{"type": kind, "coordinates": coordinates}]
    # a MultiPolygon is split into its polygons: they are checked one by one —
    # two members sharing an edge make the MultiPolygon itself invalid for OGC,
    # while each of them is a perfectly good area — and dissolved afterwards
    polygons = []
    for rings in coordinates:
        if not isinstance(rings, list):
            raise ReferentielSampleError(
                f"{label} carries a MultiPolygon whose entries are not polygons"
            )
        polygons.append({"type": "Polygon", "coordinates": rings})
    if not polygons:
        raise ReferentielSampleError(f"{label} holds an empty MultiPolygon")
    return polygons


@dataclass(frozen=True)
class SampleKeys:
    """The key set a build reads: what a golden application database references.

    ``adresse_keys`` is the app-owned ``adresse`` cache, which holds the
    addresses the sites point at. The addresses the retained buildings point at
    are added by the builder anyway — a stale cache must not ship a building
    whose suggestions answer nothing.

    ``areas`` is the geography, in the order it is to be taken; ``rank_by`` says
    how that order was decided, and ``ops`` carries the explicit SIREN list when
    the ranking was overridden. A key set whose ``rank_by`` is ``geojson``
    carries one area, and that area carries the polygon: ``--keys`` reproduces
    the geography without the file it came from.
    """

    parcelle_references: tuple[str, ...]
    rnb_ids: tuple[str, ...]
    adresse_keys: tuple[str, ...]
    areas: tuple[AreaRank, ...]
    generated_at: str
    database: str
    rank_by: str = RANK_BY_OPS
    ops: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        """How many keys of each kind, for the log and ``coverage.json``."""
        return {
            "parcelle_references": len(self.parcelle_references),
            "rnb_ids": len(self.rnb_ids),
            "adresse_keys": len(self.adresse_keys),
            "areas": len(self.areas),
        }


def export_keys(
    conn: Connection,
    *,
    database: str,
    rank_by: str = RANK_BY_OPS,
    ops: tuple[str, ...] = (),
    op_emprise: bool = True,
    geojson: GeoJSONFilter | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> SampleKeys:
    """Read the keys the app references from a golden app database.

    The three exports are the closure. The geography comes from ``rank_by``:

    * ``ops``: the territory of the organismes publics the users have rights on,
      most-used first — where a team actually works. An OP is taken through its
      ``emprise`` when the data team filled it, and through the communes of its
      own sites otherwise (``op_emprise=False`` always takes the communes);
    * ``geojson``: the polygon of ``geojson``, taken whole — an area drawn by
      hand or exported from a GIS, with no ranking and no cap (see
      :func:`parse_geojson`).

    ``ops`` replaces the ranking with an explicit SIREN list, taken in the order
    given: that is how one environment's geography is reproduced by hand. A
    ``geojson`` filter replaces it the same way — with one drawn area — and
    sets ``rank_by`` to ``geojson`` itself, because it is the geometry, not a
    ranking, that decides the geography.
    Read-only: nothing is written to the app database.
    """

    def _sorted_column(statement: str) -> tuple[str, ...]:
        # Sorted on output so that two exports of the same database produce the
        # same file, byte for byte: the artifact is then reproducible too.
        return tuple(sorted(row[0] for row in conn.execute(statement) if row[0]))

    parcelle_references = _sorted_column(
        "SELECT DISTINCT reference_cadastrale FROM site_parcelle"
        " WHERE reference_cadastrale IS NOT NULL"
    )
    _notify(on_progress, f"  {len(parcelle_references)} parcel references")
    rnb_ids = _sorted_column(
        "SELECT DISTINCT rnb_id FROM batiment_rnb WHERE rnb_id IS NOT NULL"
    )
    _notify(on_progress, f"  {len(rnb_ids)} RNB ids")
    adresse_keys = _sorted_column("SELECT cle_interop_ban FROM adresse")
    _notify(on_progress, f"  {len(adresse_keys)} cached addresses")

    if geojson is not None:
        if ops:
            raise ReferentielSampleError(
                "--op picks organismes publics: it does not go with a geojson"
                " filter, which is the whole geography by itself"
            )
        # the polygon is the geography: nothing to rank
        areas = _merge_areas((geojson_area(geojson),))
        rank_by = RANK_BY_GEOJSON
        _notify(
            on_progress,
            f"  geography: the {geojson.label} polygon, taken whole (no cap)",
        )
    elif rank_by == RANK_BY_GEOJSON:
        # the ranking is the polygon: without one there is nothing to take, and
        # falling through to the ops ranking would build a geography nobody asked
        # for while ``rank_by`` claims it is drawn
        raise ReferentielSampleError(
            "the geojson geography takes its polygon from a filter: give one"
            " (--geojson, --geojson-file), or pick another ranking"
        )
    else:
        areas = _rank_areas_by_ops(
            conn, ops, op_emprise=op_emprise, on_progress=on_progress
        )
        _notify(on_progress, f"  {len(areas)} areas, ranked by user rights")
        if not areas and ops:
            # an explicit list is a reproduction: a SIREN with nothing to take is
            # an error, not a smaller sample
            raise ReferentielSampleError(
                f"no area to take from {', '.join(ops)}: none of these organismes"
                " publics has an emprise or a site with an address — name another"
                " one, or take a drawn area with --geojson/--geojson-file"
            )
        if not areas:
            # the geography has nowhere to come from, and shipping the closure
            # alone would look like a success: say what to give instead
            raise ReferentielSampleError(
                "no organism public with a user right has an emprise or a site"
                " with an address: there is nowhere to take the geography from."
                " Name the OPs with --op, take a drawn area with"
                " --geojson/--geojson-file, or use --from-fixtures, which derives"
                " its rows from the application data"
            )

    return SampleKeys(
        parcelle_references=parcelle_references,
        rnb_ids=rnb_ids,
        adresse_keys=adresse_keys,
        areas=areas,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        database=database,
        rank_by=rank_by,
        ops=ops,
    )


def _rank_areas_by_ops(
    conn: Connection,
    ops: tuple[str, ...] = (),
    *,
    op_emprise: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[AreaRank, ...]:
    """The territory of the most-used organismes publics, in that order.

    The ranking counts the active users holding a right on each OP: an OP nobody
    has a role on is an OP nobody debugs the application with. Each OP is then
    taken whole — through its emprise when it has one, through the communes of
    its own sites otherwise, which is all that is left when the emprise is not
    filled.
    """
    communes = _op_communes(conn)
    emprises = _op_emprises(conn) if op_emprise else {}
    areas: list[AreaRank] = []
    for op_id, nom, users in _op_ranking(conn, ops):
        if op_id in emprises:
            areas.append(
                AreaRank(
                    kind=EMPRISE_AREA,
                    label=f"{op_id} {nom}",
                    code_insee=None,
                    bbox=emprises[op_id],
                    sites=sum(sites for _, _, sites in communes.get(op_id, ())),
                    users=users,
                    op_id=op_id,
                )
            )
            continue
        own = communes.get(op_id, ())
        if not own:
            _notify(
                on_progress,
                f"  OP {op_id} {nom}: no emprise and no site with an address, skipped",
            )
            continue
        areas.extend(
            AreaRank(
                kind=COMMUNE_AREA,
                label=f"{code_insee} {nom_commune}",
                code_insee=code_insee,
                bbox=None,
                sites=sites,
                users=users,
                op_id=op_id,
            )
            for code_insee, nom_commune, sites in own
        )
    return _merge_areas(areas)


def _op_ranking(
    conn: Connection, ops: tuple[str, ...] = ()
) -> tuple[tuple[str, str, int], ...]:
    """The OPs to take, as ``(siren, nom, users)``, most-used first.

    ``users`` counts the distinct active users holding a right on the OP,
    inherited rights included: an inherited right is still a way into the OP.
    With ``ops``, the list is taken as an override — those SIRENs, in that order,
    once each — and an unknown one is an error, because an explicit list is a
    reproduction and a typo must not silently ship a smaller sample.
    """
    rights = {
        row[0]: row[1]
        for row in conn.execute(
            """
            SELECT uor.op_id, count(DISTINCT uor.user_id)
            FROM user_op_role uor
            JOIN users u ON u.id = uor.user_id AND u.is_active
            WHERE uor.op_id IS NOT NULL
            GROUP BY uor.op_id
            """
        )
    }
    ops = tuple(dict.fromkeys(ops))
    if ops:
        found = dict(
            conn.execute(
                "SELECT id, nom FROM organisme_public WHERE id = ANY(%s)",
                (list(ops),),
            ).fetchall()
        )
        unknown = [op_id for op_id in ops if op_id not in found]
        if unknown:
            raise ReferentielSampleError(
                f"no organisme public with SIREN {', '.join(unknown)}:"
                " check the --op values"
            )
        return tuple((op_id, found[op_id], rights.get(op_id, 0)) for op_id in ops)
    if not rights:
        return ()
    return tuple(
        sorted(
            (
                (op_id, nom, rights[op_id])
                for op_id, nom in conn.execute(
                    "SELECT id, nom FROM organisme_public WHERE id = ANY(%s)",
                    (list(rights),),
                ).fetchall()
            ),
            key=lambda op: (-op[2], op[0]),
        )
    )


def _op_communes(conn: Connection) -> dict[str, tuple[tuple[str, str, int], ...]]:
    """Each OP's own communes, as ``(code_insee, nom, sites)``, most sites first."""
    by_op: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    for op_id, code_insee, nom_commune, sites in conn.execute(
        """
        SELECT s.op_id, a.code_insee, min(a.nom_commune), count(*) AS sites
        FROM site s
        JOIN adresse a ON a.cle_interop_ban = s.adresse_principale_id
        GROUP BY s.op_id, a.code_insee
        ORDER BY s.op_id, sites DESC, a.code_insee
        """
    ):
        by_op[op_id].append((code_insee, nom_commune, sites))
    return {op_id: tuple(items) for op_id, items in by_op.items()}


def _op_emprises(conn: Connection) -> dict[str, tuple[float, float, float, float]]:
    """The box of each OP's territory, which may or may not be filled.

    ``organisme_public.bbox`` is the precomputed box the front centres its map
    on, and ``emprise`` the polygon the data team drew; either alone is enough,
    and the stored box is preferred over measuring the polygon. An OP whose
    geometry has no extent (empty, or a box of NULLs) is left out, so it falls
    back to the communes of its sites.
    """
    emprises = {}
    for op_id, bbox, x_min, y_min, x_max, y_max in conn.execute(
        """
        SELECT id, bbox,
               ST_XMin(emprise), ST_YMin(emprise),
               ST_XMax(emprise), ST_YMax(emprise)
        FROM organisme_public
        WHERE emprise IS NOT NULL OR bbox IS NOT NULL
        """
    ):
        corners = (
            bbox
            if bbox is not None and len(bbox) == 4
            else (
                x_min,
                y_min,
                x_max,
                y_max,
            )
        )
        if any(corner is None for corner in corners):
            continue
        emprises[op_id] = tuple(float(corner) for corner in corners)
    return emprises


def _merge_areas(areas: Iterable[AreaRank]) -> tuple[AreaRank, ...]:
    """Keep one area per territory, at the rank of the first OP that carries it.

    Two OPs share a commune often (a region and its communes, typically). The
    commune is one area, taken at the position of the best-ranked OP, and the
    site counts add up so the cap sees its real weight. An emprise belongs to a
    single OP, so only a SIREN named twice could produce two of them: they are
    collapsed the same way. A geojson area is one area from the start; it is
    keyed by its label so that two filters cannot silently become one.
    """
    merged: list[AreaRank] = []
    position: dict[str, int] = {}
    for area in areas:
        key = area.code_insee or f"{area.kind}:{area.op_id or area.label}"
        if key in position:
            index = position[key]
            merged[index] = replace(
                merged[index], sites=merged[index].sites + area.sites
            )
            continue
        position[key] = len(merged)
        merged.append(area)
    return tuple(merged)


def write_keys(path: Path, keys: SampleKeys) -> Path:
    """Write ``keys.json`` (gzipped when the path ends in ``.gz``).

    The three key lists dominate the file — about 45 MB for the union of the
    two goldens — so keep it out of the repository, and gzip it when it
    travels between machines.
    """
    payload = {
        "generated_at": keys.generated_at,
        "database": keys.database,
        "counts": keys.counts,
        "rank_by": keys.rank_by,
        "ops": list(keys.ops),
        "parcelle_references": list(keys.parcelle_references),
        "rnb_ids": list(keys.rnb_ids),
        "adresse_keys": list(keys.adresse_keys),
        "areas": [_rank_payload(area) for area in keys.areas],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
    else:
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return path


def _rank_payload(area: AreaRank) -> dict[str, Any]:
    """One area of ``keys.json``, geometry included when it has one.

    The polygon is what makes a geojson key set reusable: ``--keys`` reproduces
    the geography without the file it was read from. The other kinds carry no
    geometry, and no key, so the file stays what it was.
    """
    payload = {
        "kind": area.kind,
        "label": area.label,
        "code_insee": area.code_insee,
        "bbox": list(area.bbox) if area.bbox is not None else None,
        "sites": area.sites,
        "users": area.users,
        "op_id": area.op_id,
    }
    if area.geometry is not None:
        payload["geometry"] = area.geometry
    return payload


def read_keys(path: Path) -> SampleKeys:
    """Read a ``keys.json`` written by :func:`write_keys`, plain or gzipped."""
    if not path.exists():
        raise ReferentielSampleError(
            f"{path} does not exist: run a `refresh` on a golden application"
            " database first (it writes keys.json next to the artifact), or"
            " drop --keys to export the keys again"
        )
    with path.open("rb") as handle:
        gzipped = handle.read(2) == b"\x1f\x8b"
    if gzipped:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))

    if not isinstance(payload, dict):
        raise ReferentielSampleError(f"{path} is not a keys file")
    missing = {"parcelle_references", "rnb_ids", "adresse_keys", "areas"} - set(payload)
    if missing:
        raise ReferentielSampleError(
            f"{path} is not a keys file: missing {', '.join(sorted(missing))}"
            " — a file written by an older refresh is not reusable, drop --keys to"
            " export the keys again"
        )
    rank_by = payload.get("rank_by", RANK_BY_OPS)
    if rank_by not in RANK_BY_CHOICES:
        raise ReferentielSampleError(
            f"{path} is not a keys file: unknown ranking {rank_by!r} — a file"
            " written by an older refresh is not reusable, drop --keys to export"
            " the keys again"
        )
    areas = tuple(_area_from_keys_file(path, area) for area in payload["areas"])
    # the ranking and the areas say the same thing or the file is inconsistent:
    # a geojson key set without its polygon would build the closure alone, and
    # a polygon under another ranking would publish a ranking it did not use
    drawn = any(area.kind == GEOJSON_AREA for area in areas)
    if rank_by == RANK_BY_GEOJSON and not drawn:
        raise ReferentielSampleError(
            f"{path} is not a keys file: it is ranked by {RANK_BY_GEOJSON} and"
            " carries no drawn polygon to take — export the keys again, or drop"
            " --keys"
        )
    if rank_by != RANK_BY_GEOJSON and drawn:
        raise ReferentielSampleError(
            f"{path} is not a keys file: it carries a drawn polygon, and only"
            f" the {RANK_BY_GEOJSON} ranking takes one"
        )
    return SampleKeys(
        parcelle_references=tuple(payload["parcelle_references"]),
        rnb_ids=tuple(payload["rnb_ids"]),
        adresse_keys=tuple(payload["adresse_keys"]),
        areas=areas,
        generated_at=payload.get("generated_at", "unknown"),
        database=payload.get("database", "unknown"),
        rank_by=rank_by,
        ops=tuple(payload.get("ops", ())),
    )


def _area_from_keys_file(path: Path, area: dict[str, Any]) -> AreaRank:
    """Read one area of a keys file, refusing a shape that cannot be measured."""
    kind = area.get("kind")
    if kind not in (COMMUNE_AREA, EMPRISE_AREA, GEOJSON_AREA):
        raise ReferentielSampleError(
            f"{path} is not a keys file: unknown area kind {kind!r}"
        )
    if kind == GEOJSON_AREA:
        # the polygon is validated again rather than trusted: a hand-edited
        # keys file must fail here, with its own name, and not halfway through
        # the build with a TopologyException
        parsed = parse_geojson(
            area.get("geometry"), label=f"{path} ({area.get('label')})"
        )
        return AreaRank(
            kind=GEOJSON_AREA,
            label=area.get("label", "unknown"),
            code_insee=None,
            bbox=parsed.bbox,
            sites=area.get("sites", 0),
            users=area.get("users", 0),
            op_id=area.get("op_id"),
            geometry=parsed.geometry,
        )
    bbox = area.get("bbox")
    if bbox is not None and len(bbox) != 4:
        raise ReferentielSampleError(
            f"{path} is not a keys file: area {area.get('label')!r} has no box"
        )
    code_insee = area.get("code_insee")
    if kind == COMMUNE_AREA and not code_insee:
        raise ReferentielSampleError(
            f"{path} is not a keys file: commune area {area.get('label')!r} has"
            " no INSEE code"
        )
    if kind == EMPRISE_AREA and bbox is None:
        raise ReferentielSampleError(
            f"{path} is not a keys file: emprise area {area.get('label')!r} has"
            " no box to select on"
        )
    return AreaRank(
        kind=kind,
        label=area.get("label", "unknown"),
        code_insee=code_insee,
        bbox=tuple(bbox) if bbox is not None else None,
        sites=area.get("sites", 0),
        users=area.get("users", 0),
        op_id=area.get("op_id"),
    )


# ---------------------------------------------------------------------------
# Source — the data team's schema, or the merged tables
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceLayout:
    """Where the full dataset lives in the source database.

    Two shapes are accepted, and detected rather than configured: the data
    team's ``referentiel`` schema (``legacy``) and the merged
    ``public.referentiel_*`` tables (``merged``) of an environment that already
    holds everything. The SQL is the same; only the qualified names differ.
    """

    label: str
    adresse: tuple[str, str]
    rnb: tuple[str, str]
    parcelle: tuple[str, str]

    def table(self, name: str) -> sql.Identifier:
        """Ident of one of the three tables, for SQL composition."""
        return sql.Identifier(*getattr(self, name))


MERGED_LAYOUT = SourceLayout(
    label="merged",
    adresse=("public", "referentiel_adresse"),
    rnb=("public", "referentiel_rnb"),
    parcelle=("public", "referentiel_parcelle"),
)

LEGACY_LAYOUT = SourceLayout(
    label="legacy",
    adresse=("referentiel", "adresse"),
    rnb=("referentiel", "rnb"),
    parcelle=("referentiel", "parcelle"),
)


def detect_source(conn: Connection) -> SourceLayout:
    """Detect which layout the source database carries, and refuse anything else.

    The merged tables win when both exist: an environment that already holds
    the merged dataset is the one to build from, and it is the only shape that
    also works without the data team's schema.
    """
    merged, legacy = conn.execute(
        """
        SELECT to_regclass('public.referentiel_rnb') IS NOT NULL,
               to_regclass('referentiel.rnb') IS NOT NULL
        """
    ).fetchone()
    if merged:
        return MERGED_LAYOUT
    if legacy:
        return LEGACY_LAYOUT
    raise ReferentielSampleError(
        "the source database holds neither public.referentiel_rnb (merged tables)"
        " nor referentiel.rnb (the data team's schema): check --source-url"
    )


# ---------------------------------------------------------------------------
# Plan — the closure, then the areas that fit under the cap
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableFootprint:
    """What part of a table costs: rows, and row bytes on the heap."""

    rows: int
    size_bytes: int


@dataclass(frozen=True)
class AreaFootprint:
    """An area measured on the source, before it is included or not.

    ``bbox`` is resolved here: an emprise brings its own, a commune gets the box
    of its addresses.
    """

    rank: AreaRank
    bbox: tuple[float, float, float, float]
    tables: dict[str, TableFootprint] = field(default_factory=dict)

    @property
    def rows(self) -> int:
        return sum(footprint.rows for footprint in self.tables.values())

    @property
    def size_bytes(self) -> int:
        return sum(footprint.size_bytes for footprint in self.tables.values())


@dataclass(frozen=True)
class AreaSelection:
    """The areas kept under the cap, and the first one left out."""

    areas: tuple[AreaFootprint, ...]
    size_bytes: int
    first_excluded: AreaFootprint | None


@dataclass(frozen=True)
class SamplePlan:
    """Everything the materialisation needs, plus what ``coverage.json`` says."""

    closure: dict[str, TableFootprint]
    selection: AreaSelection
    #: ``None`` when the geography is not capped: a geojson filter takes
    #: everything it covers, whatever the size.
    cap_bytes: int | None
    rank_by: str = RANK_BY_OPS

    @property
    def closure_bytes(self) -> int:
        return sum(footprint.size_bytes for footprint in self.closure.values())

    @property
    def total_bytes(self) -> int:
        return self.closure_bytes + self.selection.size_bytes

    @property
    def commune_codes(self) -> tuple[str, ...]:
        """INSEE codes taken whole: their addresses are selected exactly."""
        return tuple(
            area.rank.code_insee
            for area in self.selection.areas
            if area.rank.kind == COMMUNE_AREA and area.rank.code_insee is not None
        )

    @property
    def spatial_boxes(self) -> tuple[tuple[float, float, float, float], ...]:
        """Boxes of the areas without an INSEE code — an OP's emprise."""
        return tuple(
            area.bbox for area in self.selection.areas if area.rank.kind == EMPRISE_AREA
        )

    @property
    def boxes(self) -> tuple[tuple[float, float, float, float], ...]:
        """Every retained box: parcels and buildings are taken spatially."""
        return tuple(
            area.bbox
            for area in self.selection.areas
            if area.rank.kind in BOXED_AREA_KINDS
        )

    @property
    def geometries(self) -> tuple[dict[str, Any], ...]:
        """Polygons of the geojson areas: their rows are matched exactly.

        Never folded into :attr:`boxes`: the box of a drawn region is not the
        region, and taking it would take everything around it.
        """
        return tuple(
            area.rank.geometry
            for area in self.selection.areas
            if area.rank.kind == GEOJSON_AREA and area.rank.geometry is not None
        )


def plan_areas(
    measured: Iterable[AreaFootprint], cap_bytes: int | None
) -> AreaSelection:
    """Keep the areas, in the order given, while they fit under the cap.

    ``measured`` is consumed lazily: the caller measures an area only when the
    previous ones fitted, so stopping at the cap also stops the measurement
    work. The first area that does not fit ends the selection, and
    ``coverage.json`` records it, so the reason the geography ends where it does
    is written down rather than guessed.

    ``cap_bytes`` is ``None`` when the geography is not capped — a geojson
    filter takes everything it covers: the areas are then all kept, and nothing
    is left out.
    """
    if cap_bytes is None:
        kept = tuple(measured)
        return AreaSelection(kept, sum(area.size_bytes for area in kept), None)
    kept: list[AreaFootprint] = []
    total = 0
    for area in measured:
        if total + area.size_bytes > cap_bytes:
            return AreaSelection(tuple(kept), total, area)
        kept.append(area)
        total += area.size_bytes
    return AreaSelection(tuple(kept), total, None)


def plan_sample(
    conn: Connection,
    keys: SampleKeys,
    layout: SourceLayout,
    *,
    cap_bytes: int | None = DEFAULT_SPARE_CAP_BYTES,
    on_progress: Callable[[str], None] | None = None,
) -> SamplePlan:
    """Measure the closure and the geography of a full source dataset.

    The key tables stay on the connection afterwards: they are what
    :func:`materialize_sample` selects on.

    A geography made of a geojson polygon is never capped: the point of the
    filter is to take a whole territory, so ``cap_bytes`` is dropped rather than
    allowed to leave a truncated region behind. What it costs is still measured
    and published, which is how an operator sees the size they asked for.
    """
    _load_key_tables(conn, keys)
    closure = _measure_closure(conn, layout)
    for name, footprint in closure.items():
        _notify(
            on_progress,
            f"  closure {name}: {footprint.rows} rows,"
            f" {human_size(footprint.size_bytes)}",
        )
    if any(area.kind == GEOJSON_AREA for area in keys.areas):
        if cap_bytes is not None:
            _notify(
                on_progress,
                "  the geojson geography is taken whole: the cap does not apply",
            )
        cap_bytes = None
    # the addresses of every commune come from one pass, which the areas that
    # carry an INSEE code share; an OP emprise has none and is measured on its
    # own
    needs_communes = any(area.code_insee is not None for area in keys.areas)
    stats = _commune_address_stats(conn, layout, on_progress) if needs_communes else {}
    selection = plan_areas(
        _measure_areas(conn, keys, layout, stats, on_progress=on_progress),
        cap_bytes,
    )
    budget = "none, the whole area" if cap_bytes is None else human_size(cap_bytes)
    _notify(
        on_progress,
        f"  geography: {len(selection.areas)} areas,"
        f" {human_size(selection.size_bytes)} (cap {budget})",
    )
    if not selection.areas and selection.first_excluded is not None:
        _notify(
            on_progress,
            f"⚠️  the best-ranked area alone exceeds the cap:"
            f" {selection.first_excluded.rank.label} needs"
            f" {human_size(selection.first_excluded.size_bytes)}. The artifact"
            " holds the closure only — raise --cap-mb, or rank by something"
            " narrower",
        )
    return SamplePlan(
        closure=closure,
        selection=selection,
        cap_bytes=cap_bytes,
        rank_by=keys.rank_by,
    )


def _load_key_tables(conn: Connection, keys: SampleKeys) -> None:
    """Create the key tables of this connection and fill them with the keys."""
    values = {
        "parcelle": keys.parcelle_references,
        "rnb": keys.rnb_ids,
        "adresse": keys.adresse_keys,
    }
    for name, (table, column, column_type) in KEY_TABLES.items():
        # ``pg_temp.`` explicitly: unqualified, this DROP would also find a
        # permanent table of that name in the source database
        conn.execute(
            sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                sql.Identifier("pg_temp"), sql.Identifier(table)
            )
        )
        conn.execute(
            sql.SQL("CREATE TEMP TABLE {} ({} {} PRIMARY KEY)").format(
                sql.Identifier(table), sql.Identifier(column), sql.SQL(column_type)
            )
        )
        statement = sql.SQL("INSERT INTO {} ({}) VALUES (%s)").format(
            sql.Identifier(table), sql.Identifier(column)
        )
        rows = values[name]
        with conn.cursor() as cursor:
            for start in range(0, len(rows), KEY_BATCH):
                cursor.executemany(
                    statement, [(value,) for value in rows[start : start + KEY_BATCH]]
                )
    # without statistics the planner guesses a thousand rows for each of these
    # tables and cannot choose between a hash join over the source and an index
    # probe of the keys: it is the difference between minutes and hours
    for table, _, _ in KEY_TABLES.values():
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table)))
    conn.commit()


def _footprint(
    conn: Connection,
    source: sql.Composable,
    table: str,
    params: tuple[Any, ...] = (),
) -> TableFootprint:
    """Rows and row bytes of one selection."""
    rows, size = conn.execute(
        sql.SQL(
            "SELECT count(*), coalesce(sum(pg_column_size({alias}.*)), 0)::bigint"
            " FROM {source}"
        ).format(alias=sql.SQL(ALIASES[table]), source=source),
        params,
    ).fetchone()
    return TableFootprint(rows=rows, size_bytes=size)


def _measure_closure(
    conn: Connection, layout: SourceLayout
) -> dict[str, TableFootprint]:
    """Rows and bytes of the closure, table by table.

    The address closure is the app cache *plus* the addresses the retained
    buildings point at (``rnb.cle_interop_ban``), so a stale cache cannot ship
    a building without its addresses.
    """
    conn.execute(
        sql.SQL(
            "INSERT INTO sample_key_adresse (cle_interop_ban)"
            " SELECT DISTINCT ban_key FROM {rnb} r"
            " JOIN sample_key_rnb k ON k.rnb_id = r.rnb_id"
            " CROSS JOIN LATERAL unnest(r.cle_interop_ban) AS ban_key"
            " WHERE ban_key IS NOT NULL AND ban_key <> ''"
            " ON CONFLICT DO NOTHING"
        ).format(rnb=layout.table("rnb"))
    )
    conn.commit()

    footprints = {}
    for name in REFERENTIEL_TABLES:
        table, column, _ = KEY_TABLES[name]
        alias = sql.SQL(ALIASES[name])
        footprints[name] = _footprint(
            conn,
            sql.SQL(
                "{table} {alias} JOIN {keys} k ON k.{column} = {alias}.{column}"
            ).format(
                table=layout.table(name),
                alias=alias,
                keys=sql.Identifier(table),
                column=sql.Identifier(column),
            ),
            name,
        )
    return footprints


def _envelope(bbox: tuple[float, float, float, float]) -> sql.Composable:
    """A WGS84 rectangle as SQL, from a ``(minx, miny, maxx, maxy)`` tuple."""
    return sql.SQL("ST_MakeEnvelope({}, {}, {}, {}, 4326)").format(
        *(sql.Literal(value) for value in bbox)
    )


def _geometry_sql(geometry: dict[str, Any]) -> sql.Composable:
    """A GeoJSON geometry as WGS84 geometry, for the spatial predicates.

    ``ST_GeomFromGeoJSON`` returns SRID 0 whatever the document says: the
    predicate would then compare a 4326 column with a 0 geometry, which PostGIS
    refuses. The SRID is set explicitly, the way RFC 7946 means it.
    """
    return sql.SQL("ST_SetSRID(ST_GeomFromGeoJSON({}), 4326)").format(
        sql.Literal(json.dumps(geometry, separators=(",", ":")))
    )


def _overlaps(
    column: sql.Composable, area: sql.Composable, *, exact: bool
) -> sql.Composable:
    """``column`` touching ``area``: the box comparison, or the true shape.

    ``&&`` compares *bounding boxes* and is what the capped geography uses: the
    rows it adds are measured with it too, so the measurement is the selection.
    A geojson area carries the shape it was drawn with, and its box is not that
    shape — a region's box holds the neighbouring départements — so its
    predicates are the exact ``ST_Intersects``, which the GiST indexes still
    serve (it uses the same box test as a first filter).
    """
    if exact:
        return sql.SQL("ST_Intersects({column}, {area})").format(
            column=column, area=area
        )
    return sql.SQL("{column} && {area}").format(column=column, area=area)


@dataclass(frozen=True)
class CommuneAddressStats:
    """What one commune's addresses cost, measured in a single pass."""

    rows: int
    size_bytes: int
    bbox: tuple[float, float, float, float] | None


def _commune_address_stats(
    conn: Connection, layout: SourceLayout, on_progress: Callable[[str], None] | None
) -> dict[str, CommuneAddressStats]:
    """Measure the addresses of *every* commune in one pass.

    ``referentiel_adresse`` has no index on ``code_insee`` (the eight indexes
    are three primary keys, four GiST and one GIN), so measuring a commune at a
    time would scan 3.7 GB twice per commune — once for the box, once for the
    bytes. One ``GROUP BY`` gives all of them: ~40 communes at the cap would
    otherwise cost ~80 full scans.
    """
    _notify(on_progress, "  measuring the communes in one pass over the addresses")
    rows = conn.execute(
        sql.SQL(
            "SELECT a.code_insee, count(*),"
            "       coalesce(sum(pg_column_size(a.*)), 0)::bigint,"
            "       ST_XMin(ST_Extent(a.position)), ST_YMin(ST_Extent(a.position)),"
            "       ST_XMax(ST_Extent(a.position)), ST_YMax(ST_Extent(a.position))"
            " FROM {adresse} a GROUP BY a.code_insee"
        ).format(adresse=layout.table("adresse"))
    )
    stats = {}
    for row in rows:
        bbox = None
        if row[3] is not None:
            bbox = (float(row[3]), float(row[4]), float(row[5]), float(row[6]))
        stats[row[0]] = CommuneAddressStats(rows=row[1], size_bytes=row[2], bbox=bbox)
    return stats


def _measure_commune(
    conn: Connection,
    layout: SourceLayout,
    rank: AreaRank,
    stats: CommuneAddressStats,
) -> AreaFootprint | None:
    """Measure what one commune costs: its addresses, and its box.

    ``parcelle`` has no INSEE code and ``rnb`` only has addresses, so the
    parcel and building part of a commune is approximated by the bounding box of
    its BAN addresses. A commune without a positioned address has no box at all
    and is left out: the golden database knows it by name only.
    """
    if stats.bbox is None:
        return None
    return AreaFootprint(
        rank=rank,
        bbox=stats.bbox,
        tables={
            "adresse": TableFootprint(rows=stats.rows, size_bytes=stats.size_bytes),
            **_measure_spatial(conn, layout, _envelope(stats.bbox), exact=False),
        },
    )


def _measure_emprise(
    conn: Connection, layout: SourceLayout, rank: AreaRank
) -> AreaFootprint:
    """Measure what one OP's emprise costs, addresses included.

    An emprise carries no INSEE code, so its addresses are taken the way its
    parcels and buildings are — inside its box. The emprise box is the one the
    golden database gave, so there is nothing to resolve here.
    """
    bbox = rank.bbox
    if bbox is None:  # a keys file validated on read always carries one
        raise ReferentielSampleError(
            f"the emprise area {rank.label!r} has no box to measure"
        )
    area = _envelope(bbox)
    return AreaFootprint(
        rank=rank,
        bbox=bbox,
        tables={
            "adresse": _footprint(
                conn,
                sql.SQL("{adresse} a WHERE {match}").format(
                    adresse=layout.table("adresse"),
                    match=_overlaps(sql.SQL("a.position"), area, exact=False),
                ),
                "adresse",
            ),
            **_measure_spatial(conn, layout, area, exact=False),
        },
    )


def _measure_spatial(
    conn: Connection, layout: SourceLayout, area: sql.Composable, *, exact: bool
) -> dict[str, TableFootprint]:
    """Rows and bytes of the parcels and buildings inside an area.

    The predicates are exactly the ones :func:`materialize_sample` selects
    with, so the measurement is the size of what is added. A box overlapping one
    already retained — a commune and an OP emprise covering it, typically — is
    counted twice (the total is an upper bound, the cap is conservative), and
    the same holds for the addresses of an emprise, which are also spatial.
    """
    return {
        "parcelle": _footprint(
            conn,
            sql.SQL("{parcelle} p WHERE {match}").format(
                parcelle=layout.table("parcelle"),
                match=_overlaps(sql.SQL("p.emprise"), area, exact=exact),
            ),
            "parcelle",
        ),
        "rnb": _footprint(
            conn,
            sql.SQL("{rnb} r WHERE {match}").format(
                rnb=layout.table("rnb"),
                match=sql.SQL("({}) OR ({})").format(
                    _overlaps(sql.SQL("r.emprise"), area, exact=exact),
                    _overlaps(sql.SQL("r.position"), area, exact=exact),
                ),
            ),
            "rnb",
        ),
    }


def _measure_geojson(
    conn: Connection, layout: SourceLayout, rank: AreaRank
) -> AreaFootprint:
    """Measure what a drawn GeoJSON area costs, addresses included.

    Everything is measured against the polygon itself — the address positions
    included, which a commune takes by its INSEE code instead. There is no
    cap to fit under, but the size is still measured: it is what
    ``coverage.json`` publishes, and what an operator needs to know before the
    artifact is built.

    An area that covers no row at all is an error, not a smaller sample: the
    likeliest causes are a polygon placed in the wrong hemisphere (swapped
    latitude and longitude passes every range check) or a source that does not
    hold that territory, and shipping the closure alone — then *loading* it —
    would look like a success.
    """
    geometry = rank.geometry
    if geometry is None:  # a keys file validated on read always carries one
        raise ReferentielSampleError(
            f"the geojson area {rank.label!r} carries no polygon to measure"
        )
    bbox = rank.bbox
    if bbox is None:  # pragma: no cover - geojson_area always sets the envelope
        raise ReferentielSampleError(
            f"the geojson area {rank.label!r} has no box to publish"
        )
    area = _geometry_sql(geometry)
    footprint = AreaFootprint(
        rank=rank,
        bbox=bbox,
        tables={
            "adresse": _footprint(
                conn,
                sql.SQL("{adresse} a WHERE {match}").format(
                    adresse=layout.table("adresse"),
                    match=_overlaps(sql.SQL("a.position"), area, exact=True),
                ),
                "adresse",
            ),
            **_measure_spatial(conn, layout, area, exact=True),
        },
    )
    if footprint.rows == 0:
        raise ReferentielSampleError(
            f"the polygon of {rank.label} covers no parcel, building or address"
            " of the source: check that it is where you think it is (the"
            " coordinates are longitude, latitude, in EPSG:4326) and that the"
            " source holds that territory"
        )
    return footprint


def _measure_areas(
    conn: Connection,
    keys: SampleKeys,
    layout: SourceLayout,
    stats: dict[str, CommuneAddressStats],
    *,
    on_progress: Callable[[str], None] | None = None,
) -> Iterator[AreaFootprint]:
    """Measure the ranked areas, one at a time, lazily.

    The addresses of the communes are measured once for all of them (see
    :func:`_commune_address_stats`); the parcels and the buildings of an area
    are measured only when the previous areas fitted under the cap. An area the
    source knows by name only — a commune with no positioned address — is
    skipped rather than taking a slot under the cap.
    """
    for rank in keys.areas:
        if rank.kind == GEOJSON_AREA:
            footprint = _measure_geojson(conn, layout, rank)
        elif rank.code_insee is not None:
            footprint = _measure_commune(
                conn,
                layout,
                rank,
                stats.get(rank.code_insee, CommuneAddressStats(0, 0, None)),
            )
            if footprint is None:
                _notify(
                    on_progress,
                    f"  {rank.label}: no positioned address, skipped",
                )
                continue
        else:
            footprint = _measure_emprise(conn, layout, rank)
        _notify(
            on_progress,
            f"  {rank.label} ({rank.sites} sites, {rank.users} users):"
            f" {footprint.rows} rows, {human_size(footprint.size_bytes)}",
        )
        yield footprint


# ---------------------------------------------------------------------------
# Materialisation — the selection, written to the work schema
# ---------------------------------------------------------------------------


def _create_work_schema(conn: Connection, schema: str) -> None:
    """Own the work schema: drop any leftover, then create it empty."""
    check_work_schema(schema)
    conn.execute(
        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
    )
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    conn.commit()


def _drop_work_schema(conn: Connection, schema: str) -> None:
    check_work_schema(schema)
    conn.execute(
        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
    )
    conn.commit()


def _apply_comments(conn: Connection, schema: str) -> None:
    """Put the table and column comments the models declare on the three tables
    of ``schema``.

    The models are the reference, not the source: a comment is a fact about the
    merged table (``referentiel_rnb.hauteur`` holds the unit of the column),
    ``alembic check`` compares it, and a source — the data team's schema, a
    dump, an environment that drifted — must not be able to change it.
    ``CREATE TABLE (LIKE …)`` copies no comment, and every column is set, so a
    comment found on the source but not on the model is cleared.

    Applied to the shadow tables, before the swap: a comment follows its table
    through ``RENAME`` and ``SET SCHEMA``, and a failure here must abort the load
    while the current dataset is still in place. A utility statement takes no
    bind parameter: the comment is inlined as a literal (``Literal(None)`` is
    ``NULL``, which clears it).
    """
    for name in REFERENTIEL_TABLES:
        table = ReferentielBase.metadata.tables[f"referentiel_{name}"]
        conn.execute(
            sql.SQL("COMMENT ON TABLE {}.{} IS {}").format(
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Literal(table.comment),
            )
        )
        for column in table.columns:
            conn.execute(
                sql.SQL("COMMENT ON COLUMN {}.{}.{} IS {}").format(
                    sql.Identifier(schema),
                    sql.Identifier(name),
                    sql.Identifier(column.name),
                    sql.Literal(column.comment),
                )
            )


def _in_an_area(
    column: sql.Composable, boxes: tuple[tuple[float, float, float, float], ...]
) -> sql.Composable | None:
    """``<column> && one of the boxes``, or ``None`` when no area was kept.

    One ``&&`` per area, never ``column && ST_Collect(ARRAY[…])``: ``&&``
    compares *bounding boxes*, so a collection of the boxes of forty communes
    is one box spanning the country — and the overseas communes make it span
    more than that. The artifact would then hold everything between the areas
    instead of the areas, which is the size the cap exists to prevent. This is
    also the exact predicate :func:`_measure_spatial` prices.
    """
    if not boxes:
        return None
    return sql.SQL("({})").format(
        sql.SQL(" OR ").join(
            sql.SQL("{} && {}").format(column, _envelope(box)) for box in boxes
        )
    )


def _in_a_polygon(
    column: sql.Composable, geometries: tuple[dict[str, Any], ...]
) -> sql.Composable | None:
    """``ST_Intersects(<column>, one of the polygons)``, or ``None`` when none.

    The true predicate, not ``&&``: a geojson filter carries the shape it was
    drawn with, and taking the box of a region takes the neighbouring
    départements with it. One ``ST_Intersects`` per polygon, like the ``&&`` of
    :func:`_in_an_area`: the statement then reads area by area, and what
    :func:`_measure_spatial` priced is what is selected.
    """
    if not geometries:
        return None
    return sql.SQL("({})").format(
        sql.SQL(" OR ").join(
            _overlaps(column, _geometry_sql(geometry), exact=True)
            for geometry in geometries
        )
    )


@dataclass(frozen=True)
class InsertPass:
    """One statement of the write, and the parameters it binds.

    A table is written in two passes — the closure, then the geography — and
    each pass is a statement of its own on purpose. A row whose key is in the
    closure and a row inside a retained area are found by completely different
    access paths (a hash or nested-loop join on the key tables, a GiST scan of
    the area), and as soon as they are two branches of one ``OR`` Postgres can
    pick neither: it reads the whole source table sequentially and evaluates the
    spatial predicate on every row of it — for a drawn polygon, a
    ``ST_Intersects`` against a few thousand vertices, 20 to 60 million times.
    That is the difference between a build of minutes and one of hours.
    """

    label: str
    statement: sql.Composable
    params: tuple[Any, ...] = ()


#: The INSERT of every table, shared by its two passes: the passes differ only
#: by the ``WHERE`` they put at the end.
INSERT_TEMPLATES = {
    "parcelle": (
        "INSERT INTO {schema}.parcelle (reference_cadastrale, emprise)"
        " SELECT p.reference_cadastrale, p.emprise FROM {parcelle} p WHERE {where}"
    ),
    "rnb": (
        "INSERT INTO {schema}.rnb"
        " (rnb_id, emprise, position, cle_interop_ban, hauteur)"
        " SELECT r.rnb_id, r.emprise, r.position, r.cle_interop_ban, r.hauteur"
        " FROM {rnb} r WHERE {where}"
    ),
    "adresse": (
        "INSERT INTO {schema}.adresse"
        " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
        "  nom_commune, nom_ld, position)"
        " SELECT a.cle_interop_ban, a.numero, a.rep, a.nom_voie, a.code_postal,"
        " a.code_insee, a.nom_commune, a.nom_ld, a.position"
        " FROM {adresse} a WHERE {where}"
    ),
}


def _any_of(
    *conditions: sql.Composable | None,
) -> sql.Composable | None:
    """The conditions ``OR``-ed together, in one pair of parentheses.

    ``None`` when none of them applies: a pass with no condition writes nothing,
    rather than everything.
    """
    present = [condition for condition in conditions if condition is not None]
    if not present:
        return None
    return sql.SQL("({})").format(sql.SQL(" OR ").join(present))


def _key_of(table: str) -> sql.Composable:
    """``<alias>.<key column>`` of one of the three tables."""
    return sql.SQL("{}.{}").format(
        sql.SQL(ALIASES[table]), sql.Identifier(KEY_TABLES[table][1])
    )


def _in_the_closure(table: str) -> sql.Composable:
    """``<key> IN (SELECT <key> FROM sample_key_<table>)``: the closure, exactly.

    The key table is named: a subquery with no ``FROM`` would resolve the
    unqualified key against the *outer* table — ``key IN (key)`` — and the pass
    would write the whole source instead of the closure.
    """
    return sql.SQL("{} IN (SELECT {} FROM {})").format(
        _key_of(table),
        sql.Identifier(KEY_TABLES[table][1]),
        sql.Identifier(KEY_TABLES[table][0]),
    )


def _not_in_the_closure(table: str) -> sql.Composable:
    """``<key>`` is not one of the keys the closure has just written.

    The two passes must not overlap — a row can be both referenced by the app
    and inside a retained area — and an anti join on the key table is what keeps
    them disjoint: the key tables are exactly that intersection, and the check
    costs a hash probe on the few million rows the area selects, where a sort
    (``UNION``) or a unique index would cost the whole table.
    """
    return sql.SQL(
        "NOT EXISTS (SELECT 1 FROM {keys} k WHERE k.{column} = {key})"
    ).format(
        keys=sql.Identifier(KEY_TABLES[table][0]),
        column=sql.Identifier(KEY_TABLES[table][1]),
        key=_key_of(table),
    )


def _passes(
    table: str,
    layout: SourceLayout,
    schema: str,
    *,
    geography: sql.Composable | None,
    params: tuple[Any, ...] = (),
) -> tuple[InsertPass, ...]:
    """The two write passes of one table: the closure, then the geography."""

    def _pass(label: str, where: sql.Composable, bound: tuple[Any, ...]) -> InsertPass:
        return InsertPass(
            label=label,
            statement=sql.SQL(INSERT_TEMPLATES[table]).format(
                schema=sql.Identifier(schema),
                where=where,
                **{table: layout.table(table)},
            ),
            params=bound,
        )

    passes = [_pass("closure", _in_the_closure(table), ())]
    if geography is not None:
        passes.append(
            _pass(
                "geography",
                geography + sql.SQL(" AND ") + _not_in_the_closure(table),
                params,
            )
        )
    return tuple(passes)


def _insert_parcelle(
    plan: SamplePlan, layout: SourceLayout, schema: str
) -> tuple[InsertPass, ...]:
    return _passes(
        "parcelle",
        layout,
        schema,
        geography=_any_of(
            _in_an_area(sql.SQL("p.emprise"), plan.boxes),
            _in_a_polygon(sql.SQL("p.emprise"), plan.geometries),
        ),
    )


def _insert_rnb(
    plan: SamplePlan, layout: SourceLayout, schema: str
) -> tuple[InsertPass, ...]:
    return _passes(
        "rnb",
        layout,
        schema,
        geography=_any_of(
            _in_an_area(sql.SQL("r.emprise"), plan.boxes),
            _in_an_area(sql.SQL("r.position"), plan.boxes),
            _in_a_polygon(sql.SQL("r.emprise"), plan.geometries),
            _in_a_polygon(sql.SQL("r.position"), plan.geometries),
        ),
    )


def _insert_adresse(
    plan: SamplePlan, layout: SourceLayout, schema: str
) -> tuple[InsertPass, ...]:
    return _passes(
        "adresse",
        layout,
        schema,
        geography=_any_of(
            # an INSEE code is taken exactly, a box spatially, a polygon by its
            # shape: the three kinds of area take their addresses their own way
            sql.SQL("a.code_insee = ANY(%s)") if plan.commune_codes else None,
            _in_an_area(sql.SQL("a.position"), plan.spatial_boxes),
            _in_a_polygon(sql.SQL("a.position"), plan.geometries),
        ),
        params=(list(plan.commune_codes),) if plan.commune_codes else (),
    )


def materialize_sample(
    conn: Connection,
    plan: SamplePlan,
    layout: SourceLayout,
    *,
    schema: str = WORK_SCHEMA,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Write the selection of ``plan`` into the work schema, and count it.

    The tables are created with ``(LIKE source)``: same columns, types, typmod
    and NOT NULL as the merged tables, no index and no primary key — the loader
    builds those, so that the artifact carries what a ``pg_restore
    --section=pre-data --section=data`` would bring for the full dataset.
    """
    _create_work_schema(conn, schema)
    for name in REFERENTIEL_TABLES:
        conn.execute(
            sql.SQL("CREATE TABLE {}.{} (LIKE {})").format(
                sql.Identifier(schema), sql.Identifier(name), layout.table(name)
            )
        )
    # nothing is left open: the statements below run inside one transaction that
    # sets its own isolation level
    conn.commit()

    passes = {
        "parcelle": _insert_parcelle(plan, layout, schema),
        "rnb": _insert_rnb(plan, layout, schema),
        "adresse": _insert_adresse(plan, layout, schema),
    }
    counts: dict[str, int] = {}
    # One snapshot for the three tables: on a live source (preproduction holds
    # the applier's writes) three separate READ COMMITTED statements would cut
    # the artifact across three different instants.
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        # The closure passes hash a key table of a few million rows: with the
        # default 4 MB of work_mem that hash is written to disk in dozens of
        # batches, and every batch is a pass over the source table. The value is
        # local to the transaction, and a build is one connection on a machine
        # that is doing nothing else.
        conn.execute("SET LOCAL work_mem = '128MB'")
        for name in REFERENTIEL_TABLES:
            counts[name] = 0
            for insertion in passes[name]:
                _notify(on_progress, f"  {name} ({insertion.label}): writing…")
                cursor = conn.execute(insertion.statement, insertion.params)
                counts[name] += cursor.rowcount
                _notify(
                    on_progress,
                    f"  {name} ({insertion.label}): {cursor.rowcount} rows",
                )
    return counts


# ---------------------------------------------------------------------------
# The local dataset — derived from the committed app fixtures
# ---------------------------------------------------------------------------


def materialize_fixtures(
    conn: Connection,
    *,
    schema: str = WORK_SCHEMA,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Derive the local dataset from the rows the app fixtures loaded.

    The committed dev dump carries no referentiel data, so on a local
    environment the sample is built from the app itself: the fixture addresses
    are copied as they are (real BAN keys and positions), and the parcels and
    buildings the app references are synthesised around them — a 40 m footprint
    at the site address, because the real outline is not in the dev dump. Keys
    are real, so editing and creating a site both work; the geometry is
    plausible, which is all a dev environment needs.
    """
    migrated = conn.execute(
        "SELECT to_regclass('public.referentiel_rnb') IS NOT NULL"
    ).fetchone()[0]
    if not migrated:
        raise ReferentielSampleError(
            "the merged tables do not exist in this database: run"
            " `make migrate-db` (or `make setup-db`) before the sample"
        )
    _create_work_schema(conn, schema)
    for name in REFERENTIEL_TABLES:
        conn.execute(
            sql.SQL("CREATE TABLE {}.{} (LIKE public.{})").format(
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Identifier(f"referentiel_{name}"),
            )
        )
    conn.commit()

    statements = {
        "adresse": _fixtures_adresse(schema),
        "parcelle": _fixtures_parcelle(schema),
        "rnb": _fixtures_rnb(schema),
    }
    counts = {}
    for name in REFERENTIEL_TABLES:
        cursor = conn.execute(statements[name])
        counts[name] = cursor.rowcount
        _notify(on_progress, f"  {name}: {cursor.rowcount} rows")
    skipped = conn.execute(
        sql.SQL(
            "SELECT count(DISTINCT rnb_id) FROM batiment_rnb"
            " WHERE rnb_id IS NOT NULL AND rnb_id NOT IN"
            " (SELECT rnb_id FROM {}.rnb)"
        ).format(sql.Identifier(schema))
    ).fetchone()[0]
    if skipped:
        # a building with neither an address nor a footprint has no position to
        # carry, and `position` is NOT NULL: say it rather than drop it quietly
        _notify(
            on_progress,
            f"⚠️  {skipped} RNB ids skipped: no address and no footprint to place them",
        )
    conn.commit()
    return counts


def _fixtures_adresse(schema: str) -> sql.Composable:
    """The app-owned cache, as it stands: real keys, real positions."""
    return sql.SQL(
        "INSERT INTO {schema}.adresse"
        " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
        "  nom_commune, nom_ld, position)"
        " SELECT cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
        " nom_commune, nom_ld, position FROM public.adresse"
    ).format(schema=sql.Identifier(schema))


def _fixtures_parcelle(schema: str) -> sql.Composable:
    """One parcel per referenced cadastral reference, around its site."""
    return sql.SQL(
        "INSERT INTO {schema}.parcelle (reference_cadastrale, emprise)"
        " SELECT anchor.reference, ST_Multi(ST_Buffer(anchor.centre::geography,"
        " {radius})::geometry) FROM ("
        "   SELECT DISTINCT ON (sp.reference_cadastrale)"
        "          sp.reference_cadastrale AS reference,"
        "          coalesce(a.position, ST_Centroid(s.emprise)) AS centre"
        "   FROM site_parcelle sp"
        "   JOIN site s ON s.id = sp.site_id"
        "   LEFT JOIN adresse a ON a.cle_interop_ban = s.adresse_principale_id"
        "   WHERE sp.reference_cadastrale IS NOT NULL"
        "   ORDER BY sp.reference_cadastrale, s.id"
        " ) AS anchor"
    ).format(
        schema=sql.Identifier(schema), radius=sql.Literal(FIXTURE_FOOTPRINT_METRES)
    )


def _fixtures_rnb(schema: str) -> sql.Composable:
    """One building per referenced RNB id, at its app footprint when known.

    The position is the one of the building's own address, then of the address
    of its site, then the centroid of the footprint: a fixture footprint may be
    a placeholder square (``BAT_VERIF_001``), and a building has to land where
    the app says its site is, not where the placeholder is.
    """
    return sql.SQL(
        "INSERT INTO {schema}.rnb"
        " (rnb_id, emprise, position, cle_interop_ban, hauteur)"
        " SELECT reference.rnb_id, known.emprise,"
        "        coalesce(batiment_adresse.position, site_adresse.position,"
        "                 ST_Centroid(known.emprise)),"
        "        CASE WHEN known.adresse_principale_id IS NOT NULL"
        "             THEN ARRAY[known.adresse_principale_id]::text[]"
        "             WHEN site.adresse_principale_id IS NOT NULL"
        "             THEN ARRAY[site.adresse_principale_id]::text[]"
        "             ELSE '{{}}'::text[] END,"
        "        NULL"
        " FROM (SELECT DISTINCT rnb_id FROM batiment_rnb"
        "       WHERE rnb_id IS NOT NULL) AS reference"
        " LEFT JOIN LATERAL ("
        "   SELECT b.emprise, b.adresse_principale_id, b.site_id"
        "   FROM batiment_rnb br JOIN batiment b ON b.id = br.batiment_id"
        "   WHERE br.rnb_id = reference.rnb_id ORDER BY b.id LIMIT 1"
        " ) AS known ON true"
        " LEFT JOIN adresse AS batiment_adresse"
        "   ON batiment_adresse.cle_interop_ban = known.adresse_principale_id"
        " LEFT JOIN site ON site.id = known.site_id"
        " LEFT JOIN adresse AS site_adresse"
        "   ON site_adresse.cle_interop_ban = site.adresse_principale_id"
        " WHERE coalesce(batiment_adresse.position, site_adresse.position,"
        "                ST_Centroid(known.emprise)) IS NOT NULL"
    ).format(schema=sql.Identifier(schema))


# ---------------------------------------------------------------------------
# The committed dataset — the rows the end-to-end tests assert on
# ---------------------------------------------------------------------------


#: The dataset committed with the code, relative to the repository root: one
#: small area (Vincennes) holding the buildings, addresses and parcels the
#: front-end end-to-end tests reference by their keys. It is the default source
#: of ``refresh --from-dataset``.
DATASET_RELATIVE_PATH = Path("app", "fixtures", "referentiel", "dataset.json")

DATASET_PATH = Path(PROJECT_ROOT) / DATASET_RELATIVE_PATH

#: Where the rows of each merged table come from in the dataset: the section of
#: the file, and the column its entries are keyed by. The sections are named in
#: the plural, after the referentiel families, while the merged tables are
#: singular.
DATASET_SECTIONS: dict[str, tuple[str, str]] = {
    "rnb": ("rnb", "rnb_id"),
    "adresse": ("adresses", "cle_interop_ban"),
    "parcelle": ("parcelles", "reference_cadastrale"),
}


def read_dataset(path: Path) -> dict[str, Any]:
    """Read the committed dataset, and refuse one the loader could not trust.

    The file is hand-edited — making a new key known is a few lines — so every
    rule the insert relies on is checked here, by row, rather than discovered
    later as a ``NULL value in column … violates not-null constraint`` that
    names neither the file nor the row: each section is an object of objects,
    every row carries the identifier its section is keyed by (equal to that
    key), a building has a position, and an address has the three columns the
    merged table declares NOT NULL.

    Returns the rows of each merged table (``rnb``, ``adresse``, ``parcelle``),
    keyed by identifier, and raises :class:`ReferentielSampleError` for a file
    that is missing, is not JSON, lacks a section, or holds a row the loader
    could not insert as it stands.
    """
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ReferentielSampleError(
            f"{path} does not exist: the dataset is committed with the code, and"
            " a refresh reads it as it stands"
        ) from error
    except json.JSONDecodeError as error:
        raise ReferentielSampleError(f"{path} is not valid JSON: {error}") from error
    if not isinstance(raw, dict):
        raise ReferentielSampleError(
            f"{path} must hold an object with one section per merged table"
            f" ({', '.join(sorted(section for section, _ in DATASET_SECTIONS.values()))})"
        )

    sections: dict[str, Any] = {}
    for name in REFERENTIEL_TABLES:
        section_name, identifier = DATASET_SECTIONS[name]
        section = raw.get(section_name)
        if not isinstance(section, dict):
            raise ReferentielSampleError(
                f"{path} has no `{section_name}` object: a dataset holds one"
                " section per merged table"
            )
        for key, row in section.items():
            if not isinstance(row, dict):
                raise ReferentielSampleError(
                    f"{path}: `{section_name}.{key}` is not an object"
                )
            if row.get(identifier) != key:
                raise ReferentielSampleError(
                    f"{path}: `{section_name}.{key}` carries"
                    f" `{identifier}`={row.get(identifier)!r}: a row is keyed by"
                    " its own identifier"
                )
            _check_dataset_row(path, name, section_name, key, row)
        sections[name] = section
    return sections


def _check_dataset_row(
    path: Path, table: str, section: str, key: str, row: dict[str, Any]
) -> None:
    """Refuse a row the insert could not take as it stands.

    Only what the merged table declares NOT NULL, or what a cast would fail on:
    a building without a position, an address without its commune or its INSEE
    code, a number that is not one, a ``cle_interop_ban`` list that is not one.
    A missing footprint stays legal — both merged columns are nullable.
    ``section`` is the name the file gives those rows, ``table`` the merged one.
    """
    where = f"{path}: `{section}.{key}`"
    if table == "rnb":
        if not isinstance(row.get("position"), dict):
            raise ReferentielSampleError(
                f"{where} has no position: a building is placed by one, and the"
                " merged column is NOT NULL"
            )
        if not isinstance(row.get("cle_interop_ban"), list):
            raise ReferentielSampleError(
                f"{where} carries no `cle_interop_ban` list (use [] for a"
                " building without a BAN address)"
            )
        return
    if table == "adresse":
        missing = [
            field
            for field in ("code_postal", "code_insee", "nom_commune")
            if not row.get(field)
        ]
        if missing:
            raise ReferentielSampleError(
                f"{where} has no {', '.join(missing)}: the merged column is NOT NULL"
            )
        numero = row.get("numero")
        # a bool is an int for Python, and PostgreSQL would take it as 1
        if numero is not None and (
            isinstance(numero, bool) or not isinstance(numero, int)
        ):
            raise ReferentielSampleError(
                f"{where} carries `numero`={numero!r}: a number is an integer,"
                " not a string or a boolean"
            )


def materialize_dataset(
    conn: Connection,
    dataset: dict[str, Any],
    *,
    schema: str = WORK_SCHEMA,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Write the committed dataset into the work schema, and count it.

    Same work schema as every other builder — ``(LIKE public.…)`` tables, no
    index and no primary key — so what the dump carries, and what the loader
    rebuilds, is the artifact of the full dataset's shape.

    Args:
        conn: Connection of the database the artifact is built in.
        dataset: The sections :func:`read_dataset` returned.
        schema: Working schema to materialise into.
        on_progress: Called with one line per table.

    Returns:
        The number of rows written per table.

    Raises:
        ReferentielSampleError: The merged tables do not exist in this
            database.
    """
    migrated = conn.execute(
        "SELECT to_regclass('public.referentiel_rnb') IS NOT NULL"
    ).fetchone()[0]
    if not migrated:
        raise ReferentielSampleError(
            "the merged tables do not exist in this database: run"
            " `make migrate-db` (or `make setup-db`) before the dataset"
        )
    _create_work_schema(conn, schema)
    for name in REFERENTIEL_TABLES:
        conn.execute(
            sql.SQL("CREATE TABLE {}.{} (LIKE public.{})").format(
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Identifier(f"referentiel_{name}"),
            )
        )
    conn.commit()

    inserts = {
        "rnb": _dataset_rnb_insert(schema),
        "adresse": _dataset_adresse_insert(schema),
        "parcelle": _dataset_parcelle_insert(schema),
    }
    counts: dict[str, int] = {}
    for name in REFERENTIEL_TABLES:
        cursor = conn.execute(
            inserts[name], (json.dumps(dataset[name], ensure_ascii=False),)
        )
        counts[name] = cursor.rowcount
        _notify(on_progress, f"  {name}: {cursor.rowcount} rows")
    conn.commit()
    return counts


def _dataset_emprise(column: sql.Composable, srid: int) -> sql.Composable:
    """A dataset footprint as the merged column's ``MULTIPOLYGON``, or NULL.

    ``ST_Multi`` because the file may hold a single ``Polygon`` where the column
    takes a ``MultiPolygon``; a missing footprint stays NULL (both merged
    columns are nullable).
    """
    return sql.SQL(
        "CASE WHEN jsonb_typeof({column}) = 'object'"
        "     THEN ST_Multi(ST_SetSRID("
        "       ST_GeomFromGeoJSON(({column})::text), {srid}))"
        " END"
    ).format(column=column, srid=sql.Literal(srid))


def _dataset_rnb_insert(schema: str) -> sql.Composable:
    """One row per ``rnb`` entry, ``cle_interop_ban`` assembled from its array."""
    return sql.SQL(
        "INSERT INTO {schema}.rnb"
        " (rnb_id, emprise, position, cle_interop_ban, hauteur)"
        " SELECT body ->> 'rnb_id',"
        "        {emprise},"
        "        ST_SetSRID(ST_GeomFromGeoJSON(body ->> 'position'), {srid}),"
        "        ARRAY(SELECT jsonb_array_elements_text(body -> 'cle_interop_ban')),"
        "        (body ->> 'hauteur')::integer"
        " FROM jsonb_each(%s::jsonb) AS entry(key, body)"
    ).format(
        schema=sql.Identifier(schema),
        emprise=_dataset_emprise(sql.SQL("body -> 'emprise'"), SRID_WGS_84),
        srid=sql.Literal(SRID_WGS_84),
    )


def _dataset_adresse_insert(schema: str) -> sql.Composable:
    """One row per ``adresse`` entry; ``position`` is nullable in the file."""
    return sql.SQL(
        "INSERT INTO {schema}.adresse"
        " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
        "  nom_commune, nom_ld, position)"
        " SELECT body ->> 'cle_interop_ban',"
        "        (body ->> 'numero')::integer,"
        "        body ->> 'rep',"
        "        body ->> 'nom_voie',"
        "        body ->> 'code_postal',"
        "        body ->> 'code_insee',"
        "        body ->> 'nom_commune',"
        "        body ->> 'nom_ld',"
        "        CASE WHEN jsonb_typeof(body -> 'position') = 'object'"
        "             THEN ST_SetSRID("
        "               ST_GeomFromGeoJSON(body ->> 'position'), {srid})"
        "        END"
        " FROM jsonb_each(%s::jsonb) AS entry(key, body)"
    ).format(schema=sql.Identifier(schema), srid=sql.Literal(SRID_WGS_84))


def _dataset_parcelle_insert(schema: str) -> sql.Composable:
    """One row per ``parcelle`` entry; a parcel without an outline keeps its row."""
    return sql.SQL(
        "INSERT INTO {schema}.parcelle (reference_cadastrale, emprise)"
        " SELECT body ->> 'reference_cadastrale', {emprise}"
        " FROM jsonb_each(%s::jsonb) AS entry(key, body)"
    ).format(
        schema=sql.Identifier(schema),
        emprise=_dataset_emprise(sql.SQL("body -> 'emprise'"), SRID_WGS_84),
    )


def build_dataset_sample(
    database_url: str,
    dataset: dict[str, Any],
    *,
    path: Path | None = None,
    output: Path,
    coverage_path: Path | None = None,
    schema: str = WORK_SCHEMA,
    pg_dump: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Build the artifact of the committed dataset, and describe it.

    ``database_url`` is only a place to materialise the rows and run
    ``pg_dump``: the dataset itself needs no database to be read. ``path`` is
    the file the rows were read from, recorded in the coverage with its checksum
    — without it the coverage describes the rows but cannot say which version of
    the contract produced them.
    """
    with open_connection(database_url) as conn:
        counts = materialize_dataset(
            conn, dataset, schema=schema, on_progress=on_progress
        )
        _dump_then_forget(conn, database_url, schema, output, pg_dump, on_progress)
    coverage = coverage_payload(
        mode="dataset",
        keys=None,
        plan=None,
        layout=None,
        artifact=_artifact(output),
        counts=counts,
        dataset=None if path is None else _artifact(path),
    )
    if coverage_path is not None:
        write_coverage(coverage_path, coverage)
    return coverage


# ---------------------------------------------------------------------------
# Artifact — pg_dump / pg_restore
# ---------------------------------------------------------------------------


def pg_binary(name: str, override: str | None = None) -> str:
    """Resolve ``pg_dump``/``pg_restore``, refusing a missing binary early."""
    resolved = shutil.which(override or name)
    if not resolved:
        raise ReferentielSampleError(
            f"{name} is not on PATH: install the PostgreSQL client tools"
            " (the same major as the server, postgresql-client-* in the images)"
            " or pass its path"
        )
    return resolved


def dump_schema(
    database_url: str,
    schema: str,
    output: Path,
    *,
    pg_dump: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> Path:
    """Dump the work schema as a ``pg_dump -Fc`` artifact.

    ``--no-owner --no-privileges`` because the deployment instances allow no
    role creation, and an archive format because the artifact is loaded with
    ``pg_restore``.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    target, environment = _libpq_environment(database_url)
    _notify(on_progress, f"  dumping {schema} to {output}")
    subprocess.run(
        [
            pg_binary("pg_dump", pg_dump),
            "--dbname",
            target,
            "--schema",
            schema,
            "--no-owner",
            "--no-privileges",
            "--format=custom",
            "--compress=zstd",
            "--file",
            str(output),
        ],
        check=True,
        env=environment,
    )
    return output


def _dump_then_forget(
    conn: Connection,
    database_url: str,
    schema: str,
    output: Path,
    pg_dump: str | None,
    on_progress: Callable[[str], None] | None,
) -> None:
    """Dump the work schema, and drop it only once the dump is on disk.

    A build of the million-row closure takes minutes to hours; a dump that
    fails (missing binary, full disk) must not also destroy the selection that
    produced it. The schema is then left in place, and named in the message.
    """
    try:
        dump_schema(
            database_url, schema, output, pg_dump=pg_dump, on_progress=on_progress
        )
    except Exception:
        _notify(
            on_progress,
            f"⚠️  the dump failed: schema {schema} is left in place for inspection"
            " (the next build drops it)",
        )
        raise
    _drop_work_schema(conn, schema)


def _toc_for_schema(dump: Path, schema: str, pg_restore: str) -> Path:
    """Write a TOC restricted to the three tables of ``schema``, in ``dump``.

    A whitelist, not a blacklist: a dump of the wrong thing — the whole
    referentiels database, a full app dump, a sample built under another schema
    name — must fail here, before ``pg_restore`` starts creating tables in the
    target database. The ``SCHEMA`` entry itself is dropped: the loader creates
    the schema before restoring, so it must not depend on the dump carrying it
    *or* on it not carrying it.
    """
    listing = subprocess.run(
        [pg_restore, "--list", str(dump)],
        check=False,
        capture_output=True,
        text=True,
    )
    if listing.returncode != 0:
        # the output is captured, so it has to travel in the message: there is
        # nothing "above" for the caller to read
        raise ReferentielSampleError(
            f"{dump} is not an artifact pg_restore can list:"
            f" {listing.stderr.strip() or 'no message'}"
        )
    kept = []
    tables = set()
    for line in listing.stdout.splitlines():
        fields = line.split()
        # ``<dumpid>; <catalog oid> <oid> <TYPE…> <schema> <name…> <owner>``.
        # The schema is not at a fixed offset (``TABLE``, ``TABLE DATA`` and
        # ``COMMENT … COLUMN table.column`` all differ), so it is matched as a
        # token; the ``SCHEMA`` entry itself is dropped, because the procedure
        # creates the schema and must not depend on the dump carrying it.
        if not fields or fields[0].startswith(";"):
            continue
        if schema not in fields[1:] or fields[3] == "SCHEMA":
            continue
        # ``TABLE <schema> <name> <owner>`` and ``TABLE DATA <schema> <name>
        # <owner>``: the type may be two words, so the name is read from the
        # right, and only a ``TABLE`` entry declares a table.
        if fields[3] == "TABLE":
            tables.add(fields[-2])
        kept.append(line)
    missing = set(REFERENTIEL_TABLES) - tables
    if missing:
        raise ReferentielSampleError(
            f"{dump} holds no table {', '.join(sorted(missing))} in schema"
            f" {schema!r}: is it a referentiel sample built with the same --schema?"
        )
    descriptor, toc = tempfile.mkstemp(suffix=".toc")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write("\n".join(kept) + "\n")
    return Path(toc)


def _libpq_environment(database_url: str) -> tuple[str, dict[str, str]]:
    """The URL without its password, and an environment carrying it.

    ``pg_dump``/``pg_restore`` take the password from ``PGPASSWORD``: putting it
    in the command line would publish it to every ``ps`` on the host, and these
    run on the preproduction and production machines.
    """
    url = make_url(libpq_url(database_url))
    password = url.password or ""
    environment = (
        {**os.environ, "PGPASSWORD": password} if password else dict(os.environ)
    )
    # ``URL.set(password=None)`` keeps the password (``None`` means "unchanged"
    # there), so the credential-free URL is built explicitly.
    target = URL.create(
        drivername="postgresql",
        username=url.username,
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    )
    return target.render_as_string(hide_password=False), environment


def restore_dump(
    conn: Connection,
    database_url: str,
    dump: Path,
    *,
    schema: str = WORK_SCHEMA,
    pg_restore: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Restore ``dump`` into a freshly created work schema, data and tables only.

    ``--section=pre-data --section=data`` is what leaves the indexes and the
    primary keys out: :func:`promote_shadow` builds them under their canonical
    names, so a dump that carries its own (the data team's) cannot leave a
    production name behind.
    """
    if not dump.exists():
        raise ReferentielSampleError(f"{dump} does not exist")
    check_work_schema(schema)
    binary = pg_binary("pg_restore", pg_restore)
    target, environment = _libpq_environment(database_url)
    # the TOC is validated before anything is created in the target database: an
    # artifact of the wrong thing must leave no trace there
    toc = _toc_for_schema(dump, schema, binary)
    try:
        _create_work_schema(conn, schema)
        _notify(on_progress, f"  restoring {dump} into {schema}")
        subprocess.run(
            [
                binary,
                "--no-owner",
                "--no-privileges",
                "--section=pre-data",
                "--section=data",
                # ``--list`` (``-l``) *prints* a TOC: the one that restricts a
                # restore is ``--use-list`` (``-L``).
                "--use-list",
                str(toc),
                "--dbname",
                target,
                # all or nothing: a restore that fails half way would leave a
                # partial shadow schema, and the point of the TOC whitelist is
                # that a wrong artifact never gets that far
                "--single-transaction",
                str(dump),
            ],
            check=True,
            env=environment,
        )
    finally:
        toc.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Promotion — the shadow schema becomes public.referentiel_*
# ---------------------------------------------------------------------------


def count_referentiel_rows(conn: Connection) -> dict[str, int]:
    """Rows of the three merged tables, as the loader reports them."""
    return {
        name: conn.execute(
            sql.SQL("SELECT count(*) FROM public.{}").format(
                sql.Identifier(f"referentiel_{name}")
            )
        ).fetchone()[0]
        for name in REFERENTIEL_TABLES
    }


def _drop_primary_key(conn: Connection, schema: str, table: str) -> None:
    """Drop the primary key of the shadow table, whatever its name.

    ``pg_dump`` writes a primary key as an ``ALTER TABLE … ADD CONSTRAINT`` in
    the post-data section, so a restore restricted to pre-data brings none. When
    one is there anyway (a dump restored in full), it is a *constraint*: it has
    to be dropped as such, and an index of the canonical name cannot be dropped
    while the constraint owns it.
    """
    found = conn.execute(
        sql.SQL(
            "SELECT conname FROM pg_constraint"
            " WHERE conrelid = {}::regclass AND contype = 'p'"
        ).format(sql.Literal(f"{schema}.{table}"))
    ).fetchall()
    for (constraint,) in found:
        conn.execute(
            sql.SQL("ALTER TABLE {}.{} DROP CONSTRAINT {}").format(
                sql.Identifier(schema),
                sql.Identifier(table),
                sql.Identifier(constraint),
            )
        )


def promote_shadow(
    conn: Connection,
    *,
    schema: str = WORK_SCHEMA,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Build the canonical objects, swap the shadow tables into ``public``.

    Primary keys, then the GiST indexes, then the GIN one, all built on the
    shadow (nothing reads it, so no ``CONCURRENTLY``), with the memory a build
    of millions of rows needs, then the canonical column comments on it; then
    one short transaction drops the current tables, moves the shadow ones into
    ``public`` under their final names, and drops the shadow schema; then
    ``ANALYZE`` — a restored table has no statistics. The loader owns the shape
    of what it loads: the source's own index names and comments do not survive
    it.

    Ownership and privileges are not rebuilt: the procedure runs as the owner of
    the tables and grants nothing, so the swapped tables have the privileges of
    the role that loaded them.
    """
    check_work_schema(schema)
    # Everything built here spans millions of rows: with the default 64 MB of
    # maintenance_work_mem the unique indexes spill to temporary sorts and the
    # GiST ones make several merge passes over them, which is hours where it
    # could be minutes. A load is one connection on a machine that is doing
    # nothing else, and these are ceilings, not reservations. The worker count is
    # a ceiling too: parallel index builds are btree only, so the GiST ones take
    # whatever the server allows.
    conn.execute("SET maintenance_work_mem = '512MB'")
    conn.execute("SET max_parallel_maintenance_workers = 2")
    _notify(on_progress, f"  building the primary keys and indexes of {schema}")
    for name in REFERENTIEL_TABLES:
        constraint, column = PRIMARY_KEYS[name]
        # A restore with `--section=pre-data --section=data` brings no index, so
        # these drops cover the other cases: a promotion interrupted between two
        # steps, and a dump restored with its post-data section, whose primary
        # key is a *constraint* (an index drop would fail on it) and whose other
        # indexes carry the data team's names. Dropping and rebuilding is what
        # guarantees the canonical name either way.
        _drop_primary_key(conn, schema, name)
        conn.execute(
            sql.SQL("DROP INDEX IF EXISTS {}.{}").format(
                sql.Identifier(schema), sql.Identifier(constraint)
            )
        )
        conn.execute(
            sql.SQL("CREATE UNIQUE INDEX {} ON {}.{} ({})").format(
                sql.Identifier(constraint),
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Identifier(column),
            )
        )
        conn.execute(
            sql.SQL(
                "ALTER TABLE {}.{} ADD CONSTRAINT {} PRIMARY KEY USING INDEX {}"
            ).format(
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Identifier(constraint),
                sql.Identifier(constraint),
            )
        )
    conn.commit()

    for table, index, method, column, legacy in INDEXES:
        for obsolete in (index, legacy):
            conn.execute(
                sql.SQL("DROP INDEX IF EXISTS {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(obsolete)
                )
            )
        conn.execute(
            sql.SQL("CREATE INDEX {} ON {}.{} USING {} ({})").format(
                sql.Identifier(index),
                sql.Identifier(schema),
                sql.Identifier(table),
                sql.SQL(method),
                sql.Identifier(column),
            )
        )
    conn.commit()

    _apply_comments(conn, schema)
    conn.commit()

    _notify(on_progress, "  swapping the shadow tables into public")
    with conn.transaction():
        # Readers block for milliseconds while the swap runs; a session that
        # holds a lock on public.referentiel_* must not queue every other reader
        # behind it, so the swap gives up (and rolls back, leaving the shadow
        # in place) rather than waiting forever.
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute(
            sql.SQL("DROP TABLE IF EXISTS {}").format(
                sql.SQL(", ").join(
                    sql.Identifier("public", f"referentiel_{name}")
                    for name in REFERENTIEL_TABLES
                )
            )
        )
        for name in REFERENTIEL_TABLES:
            # Rename *before* moving: the shadow table is called ``adresse``, and
            # ``public.adresse`` (the app-owned cache) already exists — a
            # ``SET SCHEMA public`` first would collide with it.
            conn.execute(
                sql.SQL("ALTER TABLE {}.{} RENAME TO {}").format(
                    sql.Identifier(schema),
                    sql.Identifier(name),
                    sql.Identifier(f"referentiel_{name}"),
                )
            )
            conn.execute(
                sql.SQL("ALTER TABLE {}.{} SET SCHEMA public").format(
                    sql.Identifier(schema), sql.Identifier(f"referentiel_{name}")
                )
            )
        conn.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))

    _notify(on_progress, "  analyzing the merged tables")
    for name in REFERENTIEL_TABLES:
        conn.execute(
            sql.SQL("ANALYZE public.{}").format(sql.Identifier(f"referentiel_{name}"))
        )
    conn.commit()
    return count_referentiel_rows(conn)


# ---------------------------------------------------------------------------
# Commands — the orchestration the CLI calls
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Artifact:
    """What a build produced: the dump, its size and its checksum."""

    path: Path
    size_bytes: int
    sha256: str


def _artifact(path: Path) -> Artifact:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return Artifact(
        path=path, size_bytes=path.stat().st_size, sha256=digest.hexdigest()
    )


def coverage_payload(
    *,
    mode: str,
    keys: SampleKeys | None,
    plan: SamplePlan | None,
    layout: SourceLayout | None,
    artifact: Artifact,
    counts: dict[str, int],
    dataset: Artifact | None = None,
) -> dict[str, Any]:
    """What the artifact contains: which rows, from where, and its checksum.

    Outside the covered areas the parcel and building pickers answer ``422`` —
    visible and non-destructive — so the covered geography has to be published
    rather than guessed from the size of the file. Each area says what it is
    (a commune, an OP emprise or a drawn polygon), how it was ranked, and what
    it cost. ``cap_bytes`` is ``null`` for a geography taken without a cap — a
    geojson filter — whose ``spare_bytes`` is then the whole geography, not
    what was left of a budget.

    ``dataset`` names the committed file a ``dataset`` build was made from, with
    its checksum: the file is a contract with another repository, so which
    version an environment loaded has to be answerable from its coverage.
    """
    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "counts": counts,
        "artifact": {
            "file": artifact.path.name,
            "size_bytes": artifact.size_bytes,
            "sha256": artifact.sha256,
        },
    }
    if keys is not None:
        payload["keys"] = {
            "file_database": keys.database,
            "generated_at": keys.generated_at,
            "rank_by": keys.rank_by,
            "ops": list(keys.ops),
            **keys.counts,
        }
    if layout is not None:
        payload["source"] = {"layout": layout.label}
    if dataset is not None:
        payload["dataset"] = {
            "file": dataset.path.name,
            "size_bytes": dataset.size_bytes,
            "sha256": dataset.sha256,
        }
    if plan is not None:
        payload["closure"] = {
            name: {"rows": footprint.rows, "size_bytes": footprint.size_bytes}
            for name, footprint in plan.closure.items()
        }
        payload["geography"] = {
            "rank_by": plan.rank_by,
            "cap_bytes": plan.cap_bytes,
            "closure_bytes": plan.closure_bytes,
            "spare_bytes": plan.selection.size_bytes,
            "total_bytes": plan.total_bytes,
            "areas": [_area_payload(area) for area in plan.selection.areas],
            "first_excluded": (
                None
                if plan.selection.first_excluded is None
                else _area_payload(plan.selection.first_excluded)
            ),
        }
    return payload


def _area_payload(area: AreaFootprint) -> dict[str, Any]:
    """One area of the coverage: what it is, why it is there, and what it cost."""
    payload = {
        "kind": area.rank.kind,
        "label": area.rank.label,
        "code_insee": area.rank.code_insee,
        "op_id": area.rank.op_id,
        "users": area.rank.users,
        "sites": area.rank.sites,
        "bbox": list(area.bbox),
        "rows": area.rows,
        "size_bytes": area.size_bytes,
    }
    if area.rank.geometry is not None:
        # the polygon itself: it is what was taken, and the box above only
        # says where it is
        payload["geometry"] = area.rank.geometry
    return payload


def read_coverage(path: Path) -> dict[str, Any]:
    """Read a ``coverage.json`` written by a build, and check its shape."""
    if not path.exists():
        raise ReferentielSampleError(f"{path} does not exist")
    payload = json.loads(path.read_text(encoding="utf-8"))
    artifact = payload.get("artifact") if isinstance(payload, dict) else None
    if not isinstance(artifact, dict):
        raise ReferentielSampleError(
            f"{path} is not a coverage file: it describes no artifact"
        )
    if not artifact.get("sha256"):
        raise ReferentielSampleError(
            f"{path} describes no SHA-256 for its artifact: it cannot vouch for"
            " the file it is loaded with"
        )
    return payload


def verify_artifact(dump: Path, coverage: dict[str, Any]) -> None:
    """Refuse an artifact that is not the one its coverage describes.

    The load replaces three tables in one transaction: a truncated transfer or
    the artifact of another environment must be caught before that.
    """
    expected = coverage["artifact"].get("sha256")
    if not expected:
        raise ReferentielSampleError(
            "the coverage describes no SHA-256 for its artifact: it cannot vouch"
            " for what is about to replace public.referentiel_*"
        )
    if _artifact(dump).sha256 != expected:
        raise ReferentielSampleError(
            f"{dump} does not match the SHA-256 of {coverage['artifact'].get('file')}:"
            " the transfer is incomplete, or this is not that artifact"
        )


def write_coverage(path: Path, coverage: dict[str, Any]) -> Path:
    """Write ``coverage.json`` next to the artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(coverage, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def build_sample(
    keys: SampleKeys,
    *,
    source_url: str,
    output: Path,
    coverage_path: Path | None = None,
    schema: str = WORK_SCHEMA,
    cap_bytes: int | None = DEFAULT_SPARE_CAP_BYTES,
    pg_dump: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Build the artifact and its coverage from a full referentiel source.

    ``cap_bytes`` is ignored when the key set carries a geojson area: that
    geography is taken whole (see :func:`plan_sample`).
    """
    with open_connection(source_url) as conn:
        layout = detect_source(conn)
        _notify(on_progress, f"  source layout: {layout.label}")
        plan = plan_sample(
            conn, keys, layout, cap_bytes=cap_bytes, on_progress=on_progress
        )
        counts = materialize_sample(
            conn, plan, layout, schema=schema, on_progress=on_progress
        )
        _dump_then_forget(conn, source_url, schema, output, pg_dump, on_progress)
    coverage = coverage_payload(
        mode="source",
        keys=keys,
        plan=plan,
        layout=layout,
        artifact=_artifact(output),
        counts=counts,
    )
    if coverage_path is not None:
        write_coverage(coverage_path, coverage)
    return coverage


def build_fixtures_sample(
    database_url: str,
    *,
    output: Path,
    coverage_path: Path | None = None,
    schema: str = WORK_SCHEMA,
    pg_dump: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Build the local artifact from the app rows the committed fixtures loaded."""
    with open_connection(database_url) as conn:
        counts = materialize_fixtures(conn, schema=schema, on_progress=on_progress)
        _dump_then_forget(conn, database_url, schema, output, pg_dump, on_progress)
    coverage = coverage_payload(
        mode="fixtures",
        keys=None,
        plan=None,
        layout=None,
        artifact=_artifact(output),
        counts=counts,
    )
    if coverage_path is not None:
        write_coverage(coverage_path, coverage)
    return coverage


def load_sample(
    dump: Path,
    *,
    database_url: str,
    schema: str = WORK_SCHEMA,
    coverage: dict[str, Any] | None = None,
    pg_restore: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Load an artifact into ``public.referentiel_*``, and report its counts.

    ``coverage`` is the description of the artifact: when it is given, the
    SHA-256 it carries is verified first. The current tables are dropped by the
    swap, so an artifact that holds no row at all is refused as well: that is
    what a truncated dump looks like, and emptying a populated environment is
    the one mistake this procedure must not make silently.

    The environment is not checked here: this is the loader of any artifact, and
    whether the target may be replaced is what the caller knows
    (:func:`check_load_environment` is what a sample refresh calls).
    """
    _notify(
        on_progress,
        f"Replacing public.referentiel_* of {database_label(database_url)} with {dump}",
    )
    if coverage is not None:
        verify_artifact(dump, coverage)
    with open_connection(database_url) as conn:
        restore_dump(
            conn,
            database_url,
            dump,
            schema=schema,
            pg_restore=pg_restore,
            on_progress=on_progress,
        )
        _refuse_an_empty_artifact(conn, schema)
        return promote_shadow(conn, schema=schema, on_progress=on_progress)


def _refuse_an_empty_artifact(conn: Connection, schema: str) -> None:
    """Refuse to swap three empty tables over the current dataset."""
    counts = {
        name: conn.execute(
            sql.SQL("SELECT count(*) FROM {}.{}").format(
                sql.Identifier(schema), sql.Identifier(name)
            )
        ).fetchone()[0]
        for name in REFERENTIEL_TABLES
    }
    if not any(counts.values()):
        # nothing to inspect: leave the target exactly as it was
        _drop_work_schema(conn, schema)
        raise ReferentielSampleError(
            f"the artifact holds no row ({dump_label(counts)}) — refusing to"
            " replace public.referentiel_* with an empty dataset"
        )


# ---------------------------------------------------------------------------
# Refresh — the whole chain, for one command
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RefreshOutcome:
    """What a refresh produced: the keys, the artifact, and the loaded rows.

    ``keys`` and ``keys_path`` are ``None`` when no key set was involved — a
    dataset derived from the application rows, or the committed one — and
    ``keys_exported`` says whether this run produced a key set or reused one.
    ``loaded`` is ``None`` when the refresh stopped at the artifact.
    """

    keys: SampleKeys | None
    keys_path: Path | None
    keys_exported: bool
    coverage_path: Path
    coverage: dict[str, Any]
    loaded: dict[str, int] | None

    @property
    def counts(self) -> dict[str, int]:
        """Rows of each table in the artifact."""
        return self.coverage["counts"]


def check_source_options(
    *,
    source_url: str | None = None,
    keys_path: Path | None = None,
    from_fixtures: bool = False,
    from_dataset: Path | None = None,
    rank_by: str | None = None,
    ops: tuple[str, ...] = (),
    op_emprise: bool = True,
    geojson: GeoJSONFilter | None = None,
    cap_bytes: int | None = DEFAULT_SPARE_CAP_BYTES,
    cap_given: bool = False,
) -> None:
    """Refuse the options the chosen source has nothing to act on.

    The one place those combinations are judged: :func:`refresh_sample` starts
    with it, and the command calls it before it names a load target and asks its
    confirmation, so an impossible run is refused before anyone is asked to
    approve a replacement.

    A local source — ``from_fixtures`` or ``from_dataset`` — takes its rows as
    they stand: it has no source to cut, no golden database to rank and no
    geography to cap, so the options of a source sample are refused rather than
    dropped in silence. A cap is refused when it differs from the default, or
    when ``cap_given`` says the caller saw the option given: a caller holding
    bytes alone cannot tell "no cap was given" from "the default was given",
    which is what the command, holding the option, passes it for.

    Raises:
        ReferentielSampleError: Two sources at once, or an option the chosen
            source cannot use.
    """
    if from_fixtures and from_dataset is not None:
        raise ReferentielSampleError(
            "the fixtures dataset and a committed dataset are two sources: "
            "drop one of them"
        )
    if from_dataset is not None and source_url is not None:
        raise ReferentielSampleError(
            "the dataset is its own source: --source-url does not apply to it"
        )
    if from_dataset is not None and keys_path is not None:
        raise ReferentielSampleError(
            "the dataset is taken as it stands: it reads no key set"
        )
    if from_fixtures and keys_path is not None:
        raise ReferentielSampleError(
            "--from-fixtures derives its rows from the application database:"
            " it reads no key set"
        )
    if from_fixtures and geojson is not None:
        raise ReferentielSampleError(
            "the fixtures dataset derives its rows from the application data:"
            " a geojson filter does not apply to --from-fixtures"
        )
    if from_dataset is not None and geojson is not None:
        raise ReferentielSampleError(
            "the dataset is committed as it stands: a geojson filter does not"
            " apply to it"
        )
    local = from_fixtures or from_dataset is not None
    if local and (ops or not op_emprise or rank_by not in (None, RANK_BY_OPS)):
        raise ReferentielSampleError(
            "a local source has no geography to rank: --rank-by, --op and"
            " --op-emprise do not apply to --from-fixtures or --from-dataset"
        )
    if local and (cap_given or cap_bytes not in (None, DEFAULT_SPARE_CAP_BYTES)):
        raise ReferentielSampleError(
            "a local source is taken as it stands: it has no geography to cap,"
            " so --cap-mb does not apply to --from-fixtures or --from-dataset"
        )


def refresh_sample(
    *,
    keys_from_url: str,
    output: Path,
    source_url: str | None = None,
    load_into_url: str | None = None,
    keys_path: Path | None = None,
    coverage_path: Path | None = None,
    cap_bytes: int | None = DEFAULT_SPARE_CAP_BYTES,
    rank_by: str | None = None,
    ops: tuple[str, ...] = (),
    op_emprise: bool = True,
    geojson: GeoJSONFilter | None = None,
    schema: str = WORK_SCHEMA,
    from_fixtures: bool = False,
    from_dataset: Path | None = None,
    pg_dump: str | None = None,
    pg_restore: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> RefreshOutcome:
    """Export the keys, build the artifact, and load it — a whole refresh.

    ``keys_from_url`` is the golden application database the keys are read from
    (and written to ``keys.json`` next to the artifact, so that a later refresh
    can reuse them through ``keys_path``); a local dataset also builds its
    artifact there. ``source_url`` is the full referentiel database the artifact
    is cut from; it is required unless ``from_fixtures`` or ``from_dataset``
    names the rows instead — the first derives them from the application data
    (``source_url`` then falls back to ``keys_from_url``), the second reads a
    committed file. ``load_into_url`` is the target of the load: without it the
    refresh stops at the artifact.

    ``from_dataset`` reads the rows of a committed dataset instead of cutting
    them from a source: it is a third kind of source, exclusive with
    ``from_fixtures`` and ``source_url``, and it needs no key set. The artifact
    is built in ``keys_from_url`` like any other — a database to materialise
    the rows in and to dump from.

    ``rank_by``, ``ops``, ``op_emprise`` and ``geojson`` only matter when the
    keys are exported: they decide the geography (see :func:`export_keys`). A
    ``geojson`` filter replaces the ranking with one drawn area, taken whole:
    ``cap_bytes`` does not apply to it.

    Both local sources take their rows as they stand, so the geography options
    have nothing to act on: :func:`check_source_options` refuses them rather
    than dropping them in silence, whoever the caller is.

    ``rank_by`` is ``None`` when nothing was asked for, and then the ops ranking
    is used: a reused key set has to be able to tell "the default" from "the
    caller asked for this ranking", or every ``--keys`` run would warn about
    options nobody gave.

    The environment is checked first when ``load_into_url`` is given: an
    environment that serves the full dataset is refused before the hours a
    build takes (see :func:`check_load_environment`).
    """
    check_work_schema(schema)
    if load_into_url is not None:
        check_load_environment(load_into_url)
    check_source_options(
        source_url=source_url,
        keys_path=keys_path,
        from_fixtures=from_fixtures,
        from_dataset=from_dataset,
        rank_by=rank_by,
        ops=ops,
        op_emprise=op_emprise,
        geojson=geojson,
        cap_bytes=cap_bytes,
    )
    ranking = rank_by or RANK_BY_OPS
    described = coverage_path or output.parent / "coverage.json"
    keys: SampleKeys | None = None
    saved_keys: Path | None = None
    exported = False

    if from_dataset is not None:
        _notify(
            on_progress, f"Reading the committed referentiel dataset {from_dataset}"
        )
        rows = read_dataset(from_dataset)
        coverage = build_dataset_sample(
            keys_from_url,
            rows,
            path=from_dataset,
            output=output,
            coverage_path=described,
            schema=schema,
            pg_dump=pg_dump,
            on_progress=on_progress,
        )
    elif from_fixtures:
        source = source_url or keys_from_url
        _notify(
            on_progress,
            f"Deriving the sample from the application rows of {database_label(source)}",
        )
        coverage = build_fixtures_sample(
            source,
            output=output,
            coverage_path=described,
            schema=schema,
            pg_dump=pg_dump,
            on_progress=on_progress,
        )
    else:
        if source_url is None:
            raise ReferentielSampleError(
                "--source-url is required: the full referentiel database (the"
                " data team's referentiel schema, or the merged referentiel_*"
                " tables) to build the sample from. An environment without one"
                " uses --from-fixtures (derived from the application rows) or"
                " --from-dataset (the committed dataset)."
            )
        if keys_path is not None:
            saved_keys = keys_path
            keys = read_keys(keys_path)
            _notify(
                on_progress,
                f"Reusing the keys of {keys_path}: they carry the geography"
                f" ranked by {keys.rank_by}",
            )
            # only what was *asked for* counts: the default ranking is not an
            # option the user gave, and warning about it on every reuse would
            # train them to ignore the warning
            if (
                ops
                or geojson is not None
                or not op_emprise
                or (rank_by is not None and rank_by != keys.rank_by)
            ):
                _notify(
                    on_progress,
                    "⚠️  the ranking options are ignored: the geography comes"
                    f" from {keys_path} (drop --keys to rank again)",
                )
        else:
            saved_keys = output.parent / "keys.json"
            _notify(
                on_progress,
                f"Exporting the keys of {database_label(keys_from_url)}",
            )
            with open_connection(keys_from_url) as conn:
                keys = export_keys(
                    conn,
                    database=database_label(keys_from_url),
                    rank_by=ranking,
                    ops=ops,
                    op_emprise=op_emprise,
                    geojson=geojson,
                    on_progress=on_progress,
                )
            write_keys(saved_keys, keys)
            exported = True
        coverage = build_sample(
            keys,
            source_url=source_url,
            output=output,
            coverage_path=described,
            schema=schema,
            cap_bytes=cap_bytes,
            pg_dump=pg_dump,
            on_progress=on_progress,
        )

    loaded = None
    if load_into_url is not None:
        loaded = load_sample(
            output,
            database_url=load_into_url,
            schema=schema,
            coverage=coverage,
            pg_restore=pg_restore,
            on_progress=on_progress,
        )
    return RefreshOutcome(
        keys=keys,
        keys_path=saved_keys,
        keys_exported=exported,
        coverage_path=described,
        coverage=coverage,
        loaded=loaded,
    )
