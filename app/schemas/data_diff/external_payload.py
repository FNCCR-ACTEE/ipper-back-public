"""Payload contract of the *external* diffs applied to the merged tables.

Sibling of ``app.schemas.data_diff.payload``: same JSON shape (``key``,
``new``, ``old``) and same ``DiffPayloadError`` vocabulary, but a different
target — the data team's own tables (``adresse``, ``rnb``, ``parcelle``).
The two families are disjoint and each applier refuses the other's tables:
the app tables are ``unknown_table`` here, the external ones are
``external_table`` in ``load_diff_payload``.

``EXTERNAL_TABLE_SPECS`` describes, per table:

- ``key_columns``: the referentiels primary key. Identity is always read from
  ``key``, never guessed from the values;
- ``writable_columns``: the columns a diff may write;
- ``geometry_columns``: the geometry columns and their expected Shapely type
  (used by the applier for the "already up to date" comparison);
- ``required_columns``: the NOT NULL columns an ``insert`` must carry, because
  PostgreSQL validates NOT NULL on the proposed tuple *before* the conflict
  resolution — a partial upsert fails (``23502``) even on an existing
  row.
- ``physical_table``: the table written (``referentiel_{table}``). The
  ``table_name`` itself stays the data team's name, because it is what
  ``data_diff.table_name`` carries: that contract must not move with our
  storage.

Rules enforced here, before anything reaches the database:

- ``insert``/``update`` require ``new`` (a partial row: an explicit JSON
  ``null`` means "write NULL", an absent key means "column untouched");
  ``delete`` only uses ``key`` and treats ``old`` as diagnostics (drift);
- the key echoed inside ``new``/``old`` is ignored — the writer ships full rows
  for inserts and deletes — and reported in
  ``ValidatedDiff.ignored_columns``;
- geometries are hex-encoded EWKB (SRID 4326) or GeoJSON, normalized to hex
  EWKB with SRID 4326: the only encoding the referentiels accept. 2D only (the
  referentiels columns are 2D), a Polygon is promoted to MultiPolygon, and
  every other type/SRID is refused before the write (``22023``); the
  coordinates are never rounded (the value keeps its exact WKB doubles, no WKT
  round-trip);
- a table outside ``EXTERNAL_DIFF_TABLES`` — an app table in particular — is
  an ``unknown_table`` skip.

Failures raise ``DiffPayloadError`` subclasses so the consumer stores the same
``skip_reason`` whatever the target; nothing here raises a database or HTTP
error.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import struct
from typing import Annotated, Any, ClassVar

from pydantic import AfterValidator, Field, ValidationError
from shapely import wkb
from shapely.errors import ShapelyError
from shapely.geometry import (
    MultiPolygon,
    Point,
    Polygon,
    shape as shapely_shape,
)
from shapely.geometry.base import BaseGeometry

from app.constants.geo import SRID_WGS_84
from app.enums.data_diff import DataDiffTypeEnum
from app.schemas.data_diff.payload import (
    DiffKeyBase,
    DiffPatchBase,
    DiffPayloadBase,
    DiffPayloadError,
    MissingKeyError,
    UnknownTableError,
    ValidatedDiff,
    _classify_validation_error,
)
from app.utils.geometry import ewkb_hex_to_shapely, parse_ewkb_hex


#: EWKB type-word flag marking an embedded SRID (ISO 13249-3). Mirrors
#: ``app.utils.geometry``, which only needs to *read* EWKB headers.
_EWKB_SRID_FLAG = 0x20000000

#: Bounds of the referentiels ``int4`` columns: PostgreSQL refuses anything
#: outside with ``22003``, so the contract refuses it before the write.
_INT4_MIN = -(2**31)
_INT4_MAX = 2**31 - 1


def _ewkb_with_srid(value: str, srid: int) -> str:
    """Return a hex EWKB value with ``srid`` embedded in its header.

    Only the header is rewritten: the geometry bytes are left untouched, so the
    coordinates stay bit-for-bit identical. A value that already embeds the
    same SRID is returned unchanged — adding a second header would silently
    corrupt the geometry — and any other embedded SRID raises ``ValueError``,
    as does a truncated value.
    """
    data = bytes.fromhex(value)
    if len(data) < 5:
        raise ValueError("Geometry WKB is truncated")
    fmt = "<" if data[0] == 1 else ">"
    type_word = struct.unpack_from(f"{fmt}I", data, 1)[0]
    if type_word & _EWKB_SRID_FLAG:
        if len(data) < 9:
            raise ValueError("Geometry WKB is truncated (SRID flag set)")
        embedded = struct.unpack_from(f"{fmt}I", data, 5)[0]
        if embedded != srid:
            raise ValueError(f"Geometry already carries SRID {embedded}, not {srid}")
        return value.lower()

    header = (
        data[:1]
        + struct.pack(f"{fmt}I", type_word | _EWKB_SRID_FLAG)
        + struct.pack(f"{fmt}I", srid)
    )
    return (header + data[5:]).hex()


def _reject_extra_dimensions(geometry: BaseGeometry) -> None:
    """Reject Z/M geometries: the referentiels columns are 2D.

    PostGIS refuses them with ``22023 Geometry has Z dimension but column
    does not``; the contract catches it locally, like every other value
    PostgreSQL would refuse with a ``22023``.
    """
    for dimension, present in (("Z", geometry.has_z), ("M", geometry.has_m)):
        if present:
            raise ValueError(
                f"Expected a 2D geometry, got a {geometry.geom_type} "
                f"with a {dimension} dimension"
            )


def _promote_geometry(
    geometry: BaseGeometry, expected_type: type[BaseGeometry]
) -> BaseGeometry:
    """Return ``geometry`` as ``expected_type``, promoting Polygon to MultiPolygon.

    Raises ``ValueError`` for every other mismatch: the applier must skip the
    row locally instead of letting PostGIS refuse the write.
    """
    if expected_type is MultiPolygon and isinstance(geometry, Polygon):
        return MultiPolygon([geometry])
    raise ValueError(
        f"Expected a {expected_type.__name__} geometry, got {geometry.geom_type}"
    )


def normalize_referentiel_geometry(
    value: str | Mapping[str, Any], expected_type: type[BaseGeometry]
) -> str:
    """Normalize a diff geometry into the form the write path stores.

    Accepted inputs:

    - ``str``: hex-encoded EWKB or plain WKB (SRID must be ``SRID_WGS_84``
      when embedded). A value of the expected type is returned unchanged
      (lowercased), so its representation and coordinates are preserved; plain
      WKB gets an EWKB SRID 4326 header, so the stored geometry always
      carries the SRID;
    - ``Mapping``: a GeoJSON geometry (assumed WGS 84, RFC 7946);
    - a Polygon is promoted to MultiPolygon for the ``emprise`` columns, the
      data team's writer emits single-part polygons.

    The output is always hex-encoded EWKB with SRID 4326, never WKT: it is the
    encoding the referentiels accept, and it carries the coordinates as raw
    doubles, with no decimal-formatting step that could degrade them. Raises
    ``ValueError`` on any contract violation so Pydantic turns it into a
    payload skip.
    """
    if isinstance(value, str):
        return _normalize_hex_geometry(value, expected_type)
    if isinstance(value, Mapping):
        return _normalize_geojson_geometry(value, expected_type)
    raise ValueError(f"Unsupported geometry value type: {type(value).__name__}")


def _normalize_hex_geometry(value: str, expected_type: type[BaseGeometry]) -> str:
    """Normalize a hex EWKB/WKB geometry (see ``normalize_referentiel_geometry``)."""
    header = parse_ewkb_hex(value)
    if header.srid not in (None, SRID_WGS_84):
        raise ValueError(f"Expected SRID {SRID_WGS_84}, got {header.srid}")

    geometry = ewkb_hex_to_shapely(value)
    _reject_extra_dimensions(geometry)
    if not isinstance(geometry, expected_type):
        geometry = _promote_geometry(geometry, expected_type)
        return _ewkb_with_srid(wkb.dumps(geometry, hex=True), SRID_WGS_84)

    if header.srid is None:
        return _ewkb_with_srid(value.lower(), SRID_WGS_84)
    return value.lower()


def _normalize_geojson_geometry(
    value: Mapping[str, Any], expected_type: type[BaseGeometry]
) -> str:
    """Normalize a GeoJSON geometry (see ``normalize_referentiel_geometry``)."""
    if not isinstance(value.get("type"), str) or "coordinates" not in value:
        raise ValueError("GeoJSON geometry must have a 'type' string and 'coordinates'")
    try:
        geometry = shapely_shape(dict(value))
    except (
        AttributeError,
        KeyError,
        RecursionError,
        ShapelyError,
        TypeError,
        ValueError,
    ) as exc:
        # Shapely assumes a well-formed GeoJSON mapping: a hostile payload
        # (non-string "type", nested Feature, absurdly deep coordinates) raises
        # more than ValueError, and any exception escaping a validator would
        # abort the whole drain instead of skipping one row.
        raise ValueError(f"Invalid GeoJSON geometry: {exc}") from exc
    _reject_extra_dimensions(geometry)
    if not isinstance(geometry, expected_type):
        geometry = _promote_geometry(geometry, expected_type)
    return _ewkb_with_srid(wkb.dumps(geometry, hex=True), SRID_WGS_84)


def _validate_point(value: str | Mapping[str, Any]) -> str:
    return normalize_referentiel_geometry(value, Point)


def _validate_multipolygon(value: str | Mapping[str, Any]) -> str:
    return normalize_referentiel_geometry(value, MultiPolygon)


PointGeometry = Annotated[str | dict[str, Any], AfterValidator(_validate_point)]
"""Hex EWKB/WKB (SRID 4326) or GeoJSON Point, normalized to hex EWKB SRID 4326."""

MultiPolygonGeometry = Annotated[
    str | dict[str, Any], AfterValidator(_validate_multipolygon)
]
"""Hex EWKB/WKB or GeoJSON MultiPolygon (a Polygon is promoted to it)."""


# --- adresse -----------------------------------------------------------------


class AdresseKey(DiffKeyBase):
    """``referentiel.adresse`` identity: the BAN interoperability key."""

    cle_interop_ban: str = Field(..., min_length=1, max_length=30)


class AdressePatch(DiffPatchBase):
    """Writable columns of ``referentiel.adresse`` (a partial row)."""

    # The key echoed in `new`/`old` (the writer ships full rows) is dropped.
    ignored_columns: ClassVar[frozenset[str]] = frozenset({"cle_interop_ban"})

    numero: int | None = Field(None, ge=_INT4_MIN, le=_INT4_MAX)
    rep: str | None = None
    nom_voie: str | None = None
    code_postal: str | None = None
    code_insee: str | None = None
    nom_commune: str | None = None
    nom_ld: str | None = None
    position: PointGeometry | None = None


class AdresseDiffPayload(DiffPayloadBase):
    """One ``adresse`` diff."""

    key: AdresseKey
    new: AdressePatch | None = None
    old: AdressePatch | None = None


# --- rnb ---------------------------------------------------------------------


class RnbKey(DiffKeyBase):
    """``referentiel.rnb`` identity: the RNB identifier."""

    rnb_id: str = Field(..., min_length=1)


class RnbPatch(DiffPatchBase):
    """Writable columns of ``referentiel.rnb`` (a partial row)."""

    ignored_columns: ClassVar[frozenset[str]] = frozenset({"rnb_id"})

    emprise: MultiPolygonGeometry | None = None
    position: PointGeometry | None = None
    cle_interop_ban: list[str] | None = None
    # Building height **in centimetres** (the unit carried by the referentiels
    # column), ``int4``, non-negative and nullable. It must be writable here
    # (not merely tolerated), because the writer ships full rows on
    # insert/delete — an unknown column would skip the whole payload,
    # ``position``/``emprise`` included — and because a height-only update
    # would otherwise carry no writable value. The unit is relayed as-is:
    # ``app.schemas.referentiel`` documents it in the public API.
    #
    # ``ge=0`` replaces the int4 floor: a negative height is not a height, and
    # a height refused by a ``CHECK (hauteur >= 0)`` on the referentiels table
    # would come back as a check violation (``23514``), which stops the whole
    # table instead of skipping the one row the data team can read in the
    # admin stats.
    hauteur: int | None = Field(None, ge=0, le=_INT4_MAX)


class RnbDiffPayload(DiffPayloadBase):
    """One ``rnb`` diff."""

    key: RnbKey
    new: RnbPatch | None = None
    old: RnbPatch | None = None


# --- parcelle ----------------------------------------------------------------


class ParcelleKey(DiffKeyBase):
    """``referentiel.parcelle`` identity: the cadastral reference."""

    reference_cadastrale: str = Field(..., min_length=1, max_length=255)


class ParcellePatch(DiffPatchBase):
    """Writable columns of ``referentiel.parcelle`` (a partial row)."""

    ignored_columns: ClassVar[frozenset[str]] = frozenset({"reference_cadastrale"})

    emprise: MultiPolygonGeometry | None = None


class ParcelleDiffPayload(DiffPayloadBase):
    """One ``parcelle`` diff."""

    key: ParcelleKey
    new: ParcellePatch | None = None
    old: ParcellePatch | None = None


# --- registry ----------------------------------------------------------------


@dataclass(frozen=True)
class ExternalTableSpec:
    """Everything the applier needs to know about one referentiels table.

    ``writable_columns`` never contains a key column: identity comes from
    ``ValidatedDiff.key``.
    """

    payload: type[DiffPayloadBase]
    key_columns: tuple[str, ...]
    writable_columns: tuple[str, ...]
    geometry_columns: Mapping[str, type[BaseGeometry]]
    required_columns: frozenset[str]
    physical_table: str
    """Table the applier writes.

    Same columns and primary key as the data team's ``referentiel.<table>``,
    under the merged layout: ``referentiel_{table}``. ``table_name`` (and
    ``data_diff.table_name``) keeps the data team's own name: the contract with
    them must not move with our storage.
    """


def _spec(
    table: str,
    payload: type[DiffPayloadBase],
    *,
    patch: type[DiffPatchBase],
    key_columns: tuple[str, ...],
    geometry_columns: Mapping[str, type[BaseGeometry]],
    required_columns: frozenset[str] = frozenset(),
) -> ExternalTableSpec:
    """Build an ``ExternalTableSpec``, deriving the writable columns.

    The patch model is the single source of truth for the writable columns, so
    a column added to (or removed from) a patch model cannot be forgotten here.

    ``table`` is the data team's name; the physical name of the merged table is
    derived from it, never typed twice.
    """
    return ExternalTableSpec(
        payload=payload,
        key_columns=key_columns,
        writable_columns=patch.writable_columns(),
        geometry_columns=geometry_columns,
        required_columns=required_columns,
        physical_table=f"referentiel_{table}",
    )


#: ``table_name`` → contract of the **external** tables the applier may write.
#: Keys must stay in sync with ``EXTERNAL_DIFF_TABLES``
#: (pinned by tests): the app tables are not write targets of this applier.
EXTERNAL_TABLE_SPECS: dict[str, ExternalTableSpec] = {
    "adresse": _spec(
        "adresse",
        AdresseDiffPayload,
        patch=AdressePatch,
        key_columns=("cle_interop_ban",),
        geometry_columns={"position": Point},
        required_columns=frozenset({"code_insee", "code_postal", "nom_commune"}),
    ),
    "rnb": _spec(
        "rnb",
        RnbDiffPayload,
        patch=RnbPatch,
        key_columns=("rnb_id",),
        geometry_columns={"emprise": MultiPolygon, "position": Point},
        required_columns=frozenset({"cle_interop_ban", "position"}),
    ),
    "parcelle": _spec(
        "parcelle",
        ParcelleDiffPayload,
        patch=ParcellePatch,
        key_columns=("reference_cadastrale",),
        geometry_columns={"emprise": MultiPolygon},
    ),
}


def _check_required_columns(
    spec: ExternalTableSpec,
    diff_type: DataDiffTypeEnum,
    values: Mapping[str, Any],
) -> None:
    """Reject values that cannot satisfy the table's NOT NULL columns.

    PostgreSQL validates NOT NULL on the proposed tuple *before* the conflict
    resolution: a partial upsert fails (``23502``) even when the target row
    exists, and an ``insert`` may hit a key absent from the referentiels — the
    applier then has no current row to fill the gaps with. An explicit null is
    never legitimate on a NOT NULL column.
    """
    if diff_type is DataDiffTypeEnum.insert:
        missing = sorted(spec.required_columns - values.keys())
        if missing:
            raise DiffPayloadError(
                f"insert payload is missing NOT NULL column(s): {', '.join(missing)}"
            )

    nulls = sorted(
        column for column in spec.required_columns if values.get(column, ...) is None
    )
    if nulls:
        raise DiffPayloadError(
            f"{diff_type.value} payload sets NOT NULL column(s) to null: "
            f"{', '.join(nulls)}"
        )


def load_external_diff_payload(
    *,
    table_name: str,
    diff_type: str,
    payload: Mapping[str, Any] | None,
) -> ValidatedDiff:
    """Validate one external inbox row and return its applier-ready form.

    ``table_name`` must be one of ``EXTERNAL_DIFF_TABLES``: an app table
    (``site``, ``batiment``, ...) or any unknown name raises
    ``UnknownTableError`` — the external applier never writes an app table.
    Raises a ``DiffPayloadError`` subclass for every contract violation; the
    returned ``ValidatedDiff`` carries the key columns from ``key``, the
    columns to write from ``new`` and the previous values from ``old``
    (diagnostics only: they feed the drift counter, they never gate a write).

    ``old`` is validated like ``new`` — a malformed ``old`` is a writer bug
    worth surfacing — even though it never gates a write; ``ignored_columns``
    reports the key echo of ``new`` only (a ``delete`` writes nothing).
    """
    spec = EXTERNAL_TABLE_SPECS.get(table_name)
    if spec is None:
        raise UnknownTableError(
            f"Unknown table_name for the referentiels applier: {table_name!r}"
        )

    try:
        type_enum = DataDiffTypeEnum(diff_type)
    except ValueError as exc:
        raise DiffPayloadError(f"Unknown diff type: {diff_type!r}") from exc

    if not isinstance(payload, Mapping):
        raise DiffPayloadError("diff_payload must be a JSON object")

    try:
        parsed = spec.payload.model_validate(dict(payload))
    except ValidationError as exc:
        raise _classify_validation_error(exc, table_name) from exc

    key = {
        name: getattr(parsed.key, name)
        for name in type(parsed.key).model_fields
        if name in parsed.key.model_fields_set
    }
    if not key:
        raise MissingKeyError("Empty key object")

    values: dict[str, Any] = {}
    ignored: frozenset[str] = frozenset()
    if type_enum is not DataDiffTypeEnum.delete:
        if parsed.new is None:
            raise DiffPayloadError(
                f"{type_enum.value} payload requires a 'new' object "
                f"(writable columns: {', '.join(spec.writable_columns)})"
            )
        values = parsed.new.declared_values()
        ignored = parsed.new.ignored_present
        if not values:
            raise DiffPayloadError(f"{type_enum.value} payload has no writable value")
        _check_required_columns(spec, type_enum, values)

    previous = parsed.old.declared_values() if parsed.old is not None else {}

    return ValidatedDiff(
        table_name=table_name,
        diff_type=type_enum,
        key=key,
        values=values,
        previous=previous,
        ignored_columns=ignored,
    )
