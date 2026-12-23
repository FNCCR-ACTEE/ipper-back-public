import json

from geoalchemy2.elements import WKBElement
from geoalchemy2.shape import from_shape, to_shape
from pydantic import ValidationError
import pytest
from shapely.geometry import (
    MultiPolygon as ShapelyMultiPolygon,
    Point as ShapelyPoint,
    Polygon as ShapelyPolygon,
)

from app.schemas.geojson import MultiPolygon, Point


# -----------------------
# Fixtures
# -----------------------


@pytest.fixture
def point_coords() -> tuple[float, float]:
    return (2.3522219, 48.856614)  # (lon, lat)


@pytest.fixture
def point_geojson(point_coords) -> dict[str, str | list[float]]:
    lon, lat = point_coords
    return {"type": "Point", "coordinates": [lon, lat]}


@pytest.fixture
def point_wkt(point_coords) -> str:
    lon, lat = point_coords
    return f"POINT({lon} {lat})"


@pytest.fixture
def point_wkb(point_coords) -> WKBElement:
    lon, lat = point_coords
    return from_shape(ShapelyPoint(lon, lat), srid=4326)


@pytest.fixture
def point_model(point_geojson) -> Point:
    return Point.model_validate(point_geojson)


@pytest.fixture
def multipolygon_coords() -> list[list[list[list[float]]]]:
    # One polygon with one outer ring (closed)
    return [
        [
            [
                [0.0, 0.0],
                [1.0, 0.0],
                [1.0, 1.0],
                [0.0, 1.0],
                [0.0, 0.0],
            ]
        ]
    ]


@pytest.fixture
def multipolygon_tuple_coords() -> list[list[list[tuple[float, float]]]]:
    # One polygon with one outer ring (closed)
    return [
        [
            [
                (0.0, 0.0),
                (1.0, 0.0),
                (1.0, 1.0),
                (0.0, 1.0),
                (0.0, 0.0),
            ]
        ]
    ]


@pytest.fixture
def multipolygon_geojson(multipolygon_coords):
    return {"type": "MultiPolygon", "coordinates": multipolygon_coords}


@pytest.fixture
def multipolygon_wkt():
    return "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 1, 0 0)))"


@pytest.fixture
def multipolygon_wkb():
    poly = ShapelyPolygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)])
    mp = ShapelyMultiPolygon([poly])
    return from_shape(mp, srid=4326)


@pytest.fixture
def multipolygon_model(multipolygon_geojson):
    return MultiPolygon.model_validate(multipolygon_geojson)


class TestSchemaPoint:
    def test_point_rejects_wrong_type(self):
        with pytest.raises(ValidationError):
            Point.model_validate({"type": "MultiPolygon", "coordinates": [2.0, 48.0]})

    def test_point_validate_json(self, point_geojson):
        p = Point.model_validate_json(json.dumps(point_geojson))
        assert p.type == "Point"
        assert list(p.coordinates) == point_geojson["coordinates"]

    def test_point_validate_json_rejects_wkt(self, point_wkt, point_coords):
        with pytest.raises(ValidationError):
            Point.model_validate_json(json.dumps(point_wkt))

    def test_point_validate_python_from_wkb(self, point_wkb, point_coords):
        p = Point.model_validate(
            point_wkb
        )  # triggers convert_wkb_to_geojson for python mode
        assert p.type == "Point"
        assert p.coordinates[0] == pytest.approx(point_coords[0])
        assert p.coordinates[1] == pytest.approx(point_coords[1])

    def test_point_validate_python_from_wkt(self, point_wkt, point_coords):
        p = Point.model_validate(point_wkt)
        assert p.type == "Point"
        assert p.coordinates[0] == pytest.approx(point_coords[0])
        assert p.coordinates[1] == pytest.approx(point_coords[1])

    def test_point_dump_json_is_geojson(self, point_model):
        dumped = point_model.model_dump(mode="json")
        assert dumped["type"] == "Point"
        assert dumped["coordinates"] == [2.3522219, 48.856614]

    def test_point_dump_python_is_wkb(self, point_model, point_coords):
        dumped = point_model.model_dump(mode="python")
        assert isinstance(dumped, WKBElement)

        geom = to_shape(dumped)
        assert geom.x == pytest.approx(point_coords[0])
        assert geom.y == pytest.approx(point_coords[1])

    def test_point_roundtrip_wkb(self, point_wkb):
        # WKB -> model (via convert_wkb_to_geojson) -> WKB
        p = Point.model_validate(point_wkb)
        wkb2 = p.model_dump(mode="python")

        assert isinstance(wkb2, WKBElement)
        assert to_shape(wkb2).equals_exact(to_shape(point_wkb), tolerance=0.0)


class TestSchemaMultiPolygon:
    def test_multipolygon_rejects_wrong_type(self):
        with pytest.raises(ValidationError):
            MultiPolygon.model_validate({"type": "Point", "coordinates": [0.0, 0.0]})

    def test_multipolygon_validate_json(self, multipolygon_geojson):
        mp = MultiPolygon.model_validate_json(json.dumps(multipolygon_geojson))
        assert mp.type == "MultiPolygon"
        assert mp.coordinates == multipolygon_geojson["coordinates"]

    def test_multipolygon_validate_python_from_wkb(self, multipolygon_wkb):
        mp = MultiPolygon.model_validate(
            multipolygon_wkb
        )  # triggers convert_wkb_to_geojson
        assert mp.type == "MultiPolygon"
        # Basic structural sanity checks (avoid being too brittle on ring ordering)
        assert isinstance(mp.coordinates, list)
        assert isinstance(mp.coordinates[0], list)
        assert isinstance(mp.coordinates[0][0], list)
        assert len(mp.coordinates[0][0]) >= 4  # at least a ring
        assert mp.coordinates[0][0][0] == (0.0, 0.0)

    def test_multipolygon_validate_python_from_wkt(self, multipolygon_wkt):
        mp = MultiPolygon.model_validate(
            multipolygon_wkt
        )  # triggers convert_wkb_to_geojson
        assert mp.type == "MultiPolygon"
        # Basic structural sanity checks (avoid being too brittle on ring ordering)
        assert isinstance(mp.coordinates, list)
        assert isinstance(mp.coordinates[0], list)
        assert isinstance(mp.coordinates[0][0], list)
        assert len(mp.coordinates[0][0]) >= 4  # at least a ring
        assert mp.coordinates[0][0][0] == (0.0, 0.0)

    def test_multipolygon_validate_python_from_dict(self, multipolygon_tuple_coords):
        data = {"type": "MultiPolygon", "coordinates": multipolygon_tuple_coords}
        mp = MultiPolygon.model_validate(data)  # triggers convert_wkb_to_geojson
        assert mp.type == "MultiPolygon"
        # Basic structural sanity checks (avoid being too brittle on ring ordering)
        assert isinstance(mp.coordinates, list)
        assert isinstance(mp.coordinates[0], list)
        assert isinstance(mp.coordinates[0][0], list)
        assert len(mp.coordinates[0][0]) >= 4  # at least a ring
        assert mp.coordinates[0][0][0] == (0.0, 0.0)

    def test_multipolygon_dump_json_is_geojson(
        self, multipolygon_model, multipolygon_coords
    ):
        dumped = multipolygon_model.model_dump(mode="json")
        assert dumped["type"] == "MultiPolygon"
        assert dumped["coordinates"] == multipolygon_coords

    def test_multipolygon_dump_python_is_wkb(self, multipolygon_model):
        # NOTE: This will fail if MultiPolygon.as_wkb() is missing (your snippet calls it in _export).
        dumped = multipolygon_model.model_dump(mode="python")
        assert isinstance(dumped, WKBElement)

    def test_multipolygon_roundtrip_wkb(self, multipolygon_wkb):
        # WKB -> model (via convert_wkb_to_geojson) -> WKB
        mp = MultiPolygon.model_validate(multipolygon_wkb)
        wkb2 = mp.model_dump(mode="python")

        assert isinstance(wkb2, WKBElement)
        assert to_shape(wkb2).equals_exact(to_shape(multipolygon_wkb), tolerance=0.0)
