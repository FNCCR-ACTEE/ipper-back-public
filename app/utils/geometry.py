from dataclasses import dataclass
from functools import lru_cache
import logging
import struct
from typing import Any

from geoalchemy2.elements import WKBElement
from pyproj import Transformer
from shapely import wkb, wkt
from shapely.errors import ShapelyError
from shapely.geometry import (
    MultiPolygon,
    Point,
    mapping,
    shape as shapely_shape,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shapely_transform

from app.constants.geo import CRS_LAMBERT_93, CRS_WGS_84, SRID_WGS_84
from app.exceptions.geometry import UnsupportedWKBTypeError


logger = logging.getLogger(__name__)


def convert_wkb_to_geojson(wkb_element: Any) -> dict[str, Any] | None:
    """Convertit un WKBElement, bytes ou dict GeoJSON en GeoJSON."""
    if wkb_element is None:
        return None

    # déjà un dict GeoJSON
    if isinstance(wkb_element, dict):
        if "type" in wkb_element and "coordinates" in wkb_element:
            return wkb_element
        return None

    if isinstance(wkb_element, bytes):
        geom = wkb.loads(wkb_element)
    elif isinstance(wkb_element, str):
        geom = wkt.loads(wkb_element)
    elif isinstance(wkb_element, WKBElement):
        geom = wkb.loads(wkb_element.desc)
    else:
        raise UnsupportedWKBTypeError(type(wkb_element).__name__)

    return mapping(geom)


def geojson_to_shape(data: dict[str, Any] | None) -> BaseGeometry | None:
    """Convertit un dict GeoJSON en géométrie shapely, ou ``None`` si inutilisable.

    Le membre ``crs`` que certains producteurs ajoutent à leurs payloads est
    ignoré (défense en profondeur : nos propres lectures n'en émettent pas) :
    tout circule en WGS84 (SRID 4326).

    La conversion est *défensive* : un document dégénéré mais valide au sens
    JSON (anneau de deux points, partie de polygone vide ``[[], […]]``,
    coordonnée NaN, auto-intersection refusée par GEOS…) lève une erreur
    shapely/GEOS, ici convertie en ``None`` avec un log. Un payload reçu de
    l'extérieur ne doit jamais produire un 500 : l'appelant décide d'ignorer la
    géométrie ou de refuser la requête.

    Args:
        data: Dict GeoJSON (``type`` + ``coordinates``) ou None.

    Returns:
        La géométrie shapely, ou ``None`` si le document est absent, vide ou
        refusé par GEOS.
    """
    if not isinstance(data, dict) or "type" not in data or "coordinates" not in data:
        return None

    try:
        geometry = shapely_shape(
            {"type": data["type"], "coordinates": data["coordinates"]}
        )
    except (ValueError, TypeError, LookupError, ShapelyError) as exc:
        logger.warning(
            "Géométrie GeoJSON %r invalide, ignorée : %s", data.get("type"), exc
        )
        return None

    # An empty geometry (``coordinates: []``) carries no surface: it counts as
    # absent, exactly like a missing geometry (a caller's "with emprise" test
    # must not be fooled by it).
    return None if geometry.is_empty else geometry


@lru_cache(maxsize=1)
def _wgs84_to_lambert_93_transformer() -> Transformer:
    """Transformer WGS84 → Lambert-93 (construit une fois par processus)."""
    return Transformer.from_crs(CRS_WGS_84, CRS_LAMBERT_93, always_xy=True)


def to_lambert_93(geometry: BaseGeometry) -> BaseGeometry:
    """Projette une géométrie WGS84 en Lambert-93 (CRS métrique français).

    Donne des distances et des aires en mètres sans passer par la base. La
    projection est plane là où PostGIS mesure sur l'ellipsoïde
    (``::geography``) : les deux réponses diffèrent d'environ 1e-4 en relatif,
    négligeable à l'échelle d'une adresse.
    """
    return shapely_transform(_wgs84_to_lambert_93_transformer().transform, geometry)


def geojson_position(data: dict[str, Any] | None) -> tuple[float, float] | None:
    """Renvoie la position ``(lon, lat)`` d'une géométrie GeoJSON.

    Un point est renvoyé tel quel, toute autre géométrie est réduite à son
    centroïde. ``None`` quand le document est absent, vide ou refusé par GEOS.
    """
    geometry = geojson_to_shape(data)
    if geometry is None or geometry.is_empty:
        return None

    point = geometry if geometry.geom_type == "Point" else geometry.centroid
    return (point.x, point.y)


# --- Diff payload geometries -------------------------------------------------
#
# The data team ships geometries as hex-encoded EWKB with the SRID embedded
# (e.g. ``0101000020E61000001E02632860A01340C4121A0A67FF4640`` for a Point in
# WGS 84). The helpers below validate that encoding before it ever reaches
# PostGIS: a malformed payload must be skipped by the diff consumer, never sent
# as a failing statement.

#: EWKB type-word flags (PostGIS / ISO 13249-3 "Well-Known Binary").
_EWKB_Z_FLAG = 0x80000000
_EWKB_M_FLAG = 0x40000000
_EWKB_SRID_FLAG = 0x20000000

#: Base EWKB type numbers for the geometry types stored in diff payloads.
#: ISO WKB encodes Z/M variants as 1000/2000/3000 + the base number.
_EWKB_TYPE_IDS: dict[type[BaseGeometry], int] = {
    Point: 1,
    MultiPolygon: 6,
}

_EWKB_TYPE_NAMES: dict[int, str] = {
    value: key.__name__ for key, value in _EWKB_TYPE_IDS.items()
}


@dataclass(frozen=True)
class EwkbHeader:
    """Decoded header of an EWKB/WKB value (the geometry itself is not parsed)."""

    byte_order: str
    """``"<"`` (little endian) or ``">"`` (big endian)."""

    geometry_type: int
    """Base type number: 1 = Point, 6 = MultiPolygon, ..."""

    srid: int | None
    """Embedded SRID, or ``None`` for plain (non-extended) WKB."""

    has_z: bool
    has_m: bool


def parse_ewkb_hex(value: str) -> EwkbHeader:
    """Decode the header of a hex-encoded EWKB/WKB geometry.

    Raises ``ValueError`` when the value is not decodable hex, is truncated or
    has an invalid byte order.
    """
    try:
        data = bytes.fromhex(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Geometry is not hex-encoded WKB") from exc
    if len(data) < 5:
        raise ValueError("Geometry WKB is truncated")

    byte_order = data[0]
    if byte_order not in (0, 1):
        raise ValueError(f"Invalid WKB byte order: {byte_order}")
    fmt = "<" if byte_order == 1 else ">"

    type_word = struct.unpack_from(f"{fmt}I", data, 1)[0]
    has_srid = bool(type_word & _EWKB_SRID_FLAG)
    if has_srid and len(data) < 9:
        raise ValueError("Geometry WKB is truncated (SRID flag set)")

    raw_type = type_word & 0x0FFFFFFF
    # ISO WKB encodes Z/M in the type number: 1001/2001/3001 = Point Z/M/ZM.
    iso_zm = raw_type // 1000
    base_type = raw_type % 1000 if iso_zm else raw_type

    return EwkbHeader(
        byte_order=fmt,
        geometry_type=base_type,
        srid=struct.unpack_from(f"{fmt}I", data, 5)[0] if has_srid else None,
        has_z=bool(type_word & _EWKB_Z_FLAG) or iso_zm in (1, 3),
        has_m=bool(type_word & _EWKB_M_FLAG) or iso_zm in (2, 3),
    )


def ewkb_hex_to_shapely(value: str) -> BaseGeometry:
    """Parse a hex-encoded EWKB/WKB value with Shapely (the SRID is dropped).

    Raises ``ValueError`` when GEOS cannot parse the geometry.
    """
    try:
        return wkb.loads(bytes.fromhex(value))
    except (TypeError, ValueError, ShapelyError) as exc:
        raise ValueError(f"Invalid WKB geometry: {exc}") from exc


def _wrong_geometry_type(
    expected_name: str, actual_name: str, *, detail: str = ""
) -> ValueError:
    """Build the error raised for a geometry of the wrong type.

    Deliberately a ``ValueError`` and not a ``TypeError``: the payload
    validators must raise ``ValueError`` so Pydantic turns it into a
    ``ValidationError`` and the consumer skips the row instead of crashing.
    """
    return ValueError(f"Expected a {expected_name} geometry, got {actual_name}{detail}")


def normalize_geometry(
    value: str | dict[str, Any], expected_type: type[BaseGeometry]
) -> str:
    """Validate a diff payload geometry and return it as hex-encoded WKB.

    Accepted inputs:

    - ``str``: hex-encoded EWKB as produced by the data team (SRID must be the
      app's ``SRID_WGS_84`` when embedded); returned lowercased and unchanged,
      so the SRID information is preserved for the applier;
    - ``dict``: a GeoJSON object (assumed WGS 84); converted to plain WKB hex
      with Shapely.

    Raises ``ValueError`` when the value does not parse, is not an instance of
    ``expected_type`` (e.g. a Point where a MultiPolygon is required), or
    carries a SRID other than ``SRID_WGS_84``.
    """
    expected_type_id = _EWKB_TYPE_IDS[expected_type]
    expected_name = _EWKB_TYPE_NAMES[expected_type_id]

    if isinstance(value, str):
        header = parse_ewkb_hex(value)
        if header.geometry_type != expected_type_id:
            actual = _EWKB_TYPE_NAMES.get(
                header.geometry_type, str(header.geometry_type)
            )
            raise _wrong_geometry_type(
                expected_name, actual, detail=f" (EWKB type {header.geometry_type})"
            )
        if header.srid not in (None, SRID_WGS_84):
            raise ValueError(f"Expected SRID {SRID_WGS_84}, got {header.srid}")
        geometry = ewkb_hex_to_shapely(value)
        if not isinstance(geometry, expected_type):
            raise _wrong_geometry_type(expected_name, geometry.geom_type)
        return value.lower()

    if isinstance(value, dict):
        if "type" not in value or "coordinates" not in value:
            raise ValueError("GeoJSON geometry must have 'type' and 'coordinates'")
        try:
            geometry = shapely_shape(value)
        except (ValueError, TypeError, ShapelyError) as exc:
            raise ValueError(f"Invalid GeoJSON geometry: {exc}") from exc
        if not isinstance(geometry, expected_type):
            raise _wrong_geometry_type(expected_name, geometry.geom_type)
        # GeoJSON (RFC 7946) has no SRID; coordinates are WGS 84.
        return wkb.dumps(geometry, hex=True)

    raise ValueError(f"Unsupported geometry value type: {type(value).__name__}")
