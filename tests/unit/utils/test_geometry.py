import struct
from unittest.mock import MagicMock

from geoalchemy2.elements import WKBElement
import pytest
from shapely.geometry import MultiPolygon, Point, Polygon, mapping
from shapely.wkb import dumps

from app.exceptions.geometry import UnsupportedWKBTypeError
from app.utils.geometry import (
    convert_wkb_to_geojson,
    geojson_position,
    geojson_to_shape,
    normalize_geometry,
    parse_ewkb_hex,
    to_lambert_93,
)


class TestGeojsonToShape:
    """The guarded GeoJSON → shapely conversion used for API payloads."""

    @staticmethod
    def _multipolygon(ring: list) -> dict:
        return {"type": "MultiPolygon", "coordinates": [[ring]]}

    def test_valid_polygon(self):
        data = self._multipolygon(
            [[2.29, 48.83], [2.30, 48.83], [2.30, 48.84], [2.29, 48.83]]
        )

        geometry = geojson_to_shape(data)

        assert geometry is not None
        assert geometry.geom_type == "MultiPolygon"

    def test_ignores_the_crs_member(self):
        data = {
            "type": "MultiPolygon",
            "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
            "coordinates": [
                [[[2.29, 48.83], [2.30, 48.83], [2.30, 48.84], [2.29, 48.83]]]
            ],
        }

        assert geojson_to_shape(data) is not None

    @pytest.mark.parametrize(
        "data",
        [
            None,
            {},
            {"type": "MultiPolygon"},
            {"coordinates": []},
            # Two-point ring: shapely refuses to build a linearring.
            {"type": "MultiPolygon", "coordinates": [[[[2.29, 48.83], [2.3, 48.84]]]]},
            # Empty polygon part mixed with a valid one: shapely raises IndexError.
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [],
                    [[[2.29, 48.83], [2.30, 48.83], [2.30, 48.84], [2.29, 48.83]]],
                ],
            },
            # No coordinate at all: not a usable geometry.
            {"type": "MultiPolygon", "coordinates": []},
        ],
    )
    def test_unusable_documents_return_none(self, data, caplog):
        """A malformed payload from the outside must never raise a 500."""
        assert geojson_to_shape(data) is None


class TestWKBConversion:
    """Tests pour la conversion WKB vers GeoJSON."""

    def test_convert_wkb_to_geojson_dict_input(self):
        """Test convert_wkb_to_geojson avec un dict GeoJSON en entrée."""
        geojson_dict = {"type": "Point", "coordinates": [1.5, 2.5]}

        result = convert_wkb_to_geojson(geojson_dict)

        assert result == geojson_dict

    def test_convert_wkb_to_geojson_invalid_dict(self):
        """Test convert_wkb_to_geojson avec un dict invalide."""
        invalid_dict = {"invalid": "data"}

        result = convert_wkb_to_geojson(invalid_dict)

        assert result is None

    def test_convert_wkb_to_geojson_none(self):
        """Test convert_wkb_to_geojson avec None."""
        result = convert_wkb_to_geojson(None)
        assert result is None

    def test_convert_wkb_to_geojson_bytes(self):
        """Test convert_wkb_to_geojson avec des bytes."""
        point = Point(1.5, 2.5)
        wkb_bytes = dumps(point)
        expected_dict = mapping(point)

        result = convert_wkb_to_geojson(wkb_bytes)

        assert result == expected_dict

    def test_convert_wkb_to_geojson_wkb_element(self):
        """Test convert_wkb_to_geojson avec un WKBElement."""
        point = Point(1.5, 2.5)
        wkb_bytes = dumps(point)
        wkb_element = MagicMock(spec=WKBElement)
        wkb_element.desc = wkb_bytes
        expected_dict = mapping(point)

        result = convert_wkb_to_geojson(wkb_element)

        assert result == expected_dict

    def test_convert_wkb_to_geojson_unsupported_type(self):
        """Test convert_wkb_to_geojson avec un type non supporté."""
        with pytest.raises(UnsupportedWKBTypeError):
            convert_wkb_to_geojson(123)

    def test_convert_wkb_to_geojson_valid_point(self):
        """Test conversion d'un WKB valide (Point)"""
        point = Point(1.5, 2.5)
        wkb_element = dumps(point)
        expected_dict = mapping(point)

        result = convert_wkb_to_geojson(wkb_element)

        assert result == expected_dict


# --- Diff payload geometries (app/schemas/data_diff) -------------------------
#
# Real WGS 84 EWKB values (the encoding the data team ships), plus crafted WKB
# variants for the encodings the payload validator must reject.

POINT_EWKB_HEX = "0101000020E61000001E02632860A01340C4121A0A67FF4640"
MULTIPOLYGON_EWKB_HEX = (
    "0106000020E61000000100000001030000000100000005000000"
    "12B8113D25C6F93F72109FB1E20946403708E703C9C5F93FE3F6976CE3094640"
    "35CCD4B3AEC5F93F8363D0E8E10946400A55667811C6F93FBD89812EE1094640"
    "12B8113D25C6F93F72109FB1E2094640"
)


def _ewkb_with_srid(geometry_hex: str, srid: int) -> str:
    """Re-encode a WKB hex value as EWKB carrying ``srid``."""
    data = bytes.fromhex(geometry_hex)
    byte_order = data[0]
    fmt = "<" if byte_order == 1 else ">"
    type_word = struct.unpack_from(f"{fmt}I", data, 1)[0]
    header = (
        bytes([byte_order])
        + struct.pack(f"{fmt}I", type_word | 0x20000000)
        + struct.pack(f"{fmt}I", srid)
    )
    return (header + data[5:]).hex()


class TestParseEwkbHex:
    """Tests du décodage d'en-tête EWKB/WKB (géométries de payload de diff)."""

    def test_parses_point_with_embedded_srid(self):
        header = parse_ewkb_hex(POINT_EWKB_HEX)

        assert header.byte_order == "<"
        assert header.geometry_type == 1
        assert header.srid == 4326
        assert header.has_z is False
        assert header.has_m is False

    def test_parses_multipolygon_with_embedded_srid(self):
        header = parse_ewkb_hex(MULTIPOLYGON_EWKB_HEX)

        assert header.geometry_type == 6
        assert header.srid == 4326

    def test_plain_wkb_has_no_srid(self):
        header = parse_ewkb_hex(dumps(Point(1.5, 2.5)).hex())

        assert header.geometry_type == 1
        assert header.srid is None

    def test_iso_zm_type_numbers_are_normalized(self):
        # ISO WKB: 1001 = Point Z, 2001 = Point M, 3001 = Point ZM.
        point_z = (
            bytes([1]) + struct.pack("<I", 1001) + struct.pack("<3d", 1.0, 2.0, 3.0)
        ).hex()

        header = parse_ewkb_hex(point_z)

        assert header.geometry_type == 1
        assert header.has_z is True
        assert header.has_m is False

    def test_ewkb_z_flag_is_detected(self):
        point_z = (
            bytes([1])
            + struct.pack("<I", 1 | 0x80000000)
            + struct.pack("<3d", 1.0, 2.0, 3.0)
        ).hex()

        assert parse_ewkb_hex(point_z).has_z is True

    @pytest.mark.parametrize("value", ["not-hex", "0101", ""])
    def test_rejects_malformed_values(self, value):
        with pytest.raises(ValueError):
            parse_ewkb_hex(value)

    def test_rejects_invalid_byte_order(self):
        with pytest.raises(ValueError):
            parse_ewkb_hex("02" + POINT_EWKB_HEX[2:])

    def test_rejects_truncated_srid_header(self):
        # SRID flag set but the 4 SRID bytes are missing.
        truncated = (bytes([1]) + struct.pack("<I", 0x20000001)).hex()

        with pytest.raises(ValueError):
            parse_ewkb_hex(truncated)


class TestNormalizeGeometry:
    """Tests de la validation/normalisation des géométries de payload."""

    def test_hex_ewkb_is_preserved_and_lowercased(self):
        result = normalize_geometry(POINT_EWKB_HEX.upper(), Point)

        assert result == POINT_EWKB_HEX.lower()
        assert parse_ewkb_hex(result).srid == 4326

    def test_geojson_point_is_converted_to_wkb_hex(self):
        result = normalize_geometry(
            {"type": "Point", "coordinates": [2.0, 48.0]}, Point
        )

        header = parse_ewkb_hex(result)
        assert header.geometry_type == 1
        assert header.srid is None  # GeoJSON has no SRID: WGS 84 by default

    def test_geojson_multipolygon_is_accepted(self):
        geojson = mapping(
            MultiPolygon(
                [Polygon([(2.0, 48.0), (3.0, 48.0), (3.0, 49.0), (2.0, 49.0)])]
            )
        )

        result = normalize_geometry(geojson, MultiPolygon)

        assert parse_ewkb_hex(result).geometry_type == 6

    def test_wrong_geometry_type_is_rejected(self):
        with pytest.raises(ValueError, match="MultiPolygon"):
            normalize_geometry(POINT_EWKB_HEX, MultiPolygon)

    def test_wrong_geojson_type_is_rejected(self):
        with pytest.raises(ValueError, match="MultiPolygon"):
            normalize_geometry(
                {"type": "Point", "coordinates": [2.0, 48.0]}, MultiPolygon
            )

    def test_wrong_srid_is_rejected(self):
        lambert = _ewkb_with_srid(dumps(Point(2.0, 48.0)).hex(), 2154)

        with pytest.raises(ValueError, match="SRID"):
            normalize_geometry(lambert, Point)

    @pytest.mark.parametrize(
        "value",
        [
            {"coordinates": [2.0, 48.0]},
            {"type": "Point"},
            {"type": "Point", "coordinates": [2.0, 48.0, 3.0, 4.0]},
        ],
    )
    def test_malformed_geojson_is_rejected(self, value):
        with pytest.raises(ValueError):
            normalize_geometry(value, Point)

    def test_unsupported_value_type_is_rejected(self):
        with pytest.raises(ValueError, match="Unsupported geometry value type"):
            normalize_geometry(123, Point)


class TestToLambert93:
    """The WGS84 → Lambert-93 projection backing metric distances and areas."""

    def test_paris_is_projected_on_the_lambert_grid(self):
        point = to_lambert_93(Point(2.4255611, 48.8481729))

        assert point.x == pytest.approx(657_844.82, abs=0.01)
        assert point.y == pytest.approx(6_861_056.58, abs=0.01)

    def test_distances_are_metric(self):
        """Two points 0.001° apart on the same meridian are 111.19 m apart in
        Lambert-93 (the geodesic answer, 111.21 m, is within 0.02 %)."""
        south = to_lambert_93(Point(2.4255611, 48.8481729))
        north = to_lambert_93(Point(2.4255611, 48.8491729))

        assert south.distance(north) == pytest.approx(111.2, abs=0.5)

    def test_areas_are_metric(self):
        """A 0.01° x 0.01° square near Paris covers ~0.816 km² once projected:
        degree coordinates would give a meaningless area."""
        square = to_lambert_93(
            Polygon(
                [
                    [2.29, 48.83],
                    [2.30, 48.83],
                    [2.30, 48.84],
                    [2.29, 48.84],
                    [2.29, 48.83],
                ]
            )
        )

        assert square.area == pytest.approx(816_201.83, rel=1e-6)


class TestGeojsonPosition:
    """The (lon, lat) position of a GeoJSON payload (centroid as fallback)."""

    def test_point_is_returned_as_is(self):
        data = {"type": "Point", "coordinates": [2.29, 48.83]}

        assert geojson_position(data) == (2.29, 48.83)

    def test_other_geometries_fall_back_on_their_centroid(self):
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

        assert geojson_position(data) == pytest.approx((2.295, 48.835))

    @pytest.mark.parametrize(
        "data",
        [
            None,
            {},
            {"type": "Point"},
            {"type": "Point", "coordinates": []},
            {"type": "MultiPolygon", "coordinates": [[]]},
            # Two-point ring: shapely refuses to build a linearring.
            {"type": "MultiPolygon", "coordinates": [[[[2.29, 48.83], [2.3, 48.84]]]]},
        ],
    )
    def test_unusable_geometry_has_no_position(self, data):
        assert geojson_position(data) is None
