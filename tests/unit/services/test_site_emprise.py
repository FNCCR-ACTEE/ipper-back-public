"""Unit tests for the site/batiment emprise spatial helper."""

from uuid import uuid4

from geoalchemy2.shape import from_shape
from shapely import MultiPolygon, Polygon
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql

from app.constants.geo import SRID_WGS_84
from app.models.batiment import Batiment
from app.services.site_emprise import as_wgs84


_SQUARE = MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)])])


class TestAsWgs84:
    def test_element_without_srid_is_rebound_to_wgs84(self):
        """from_shape() without srid yields srid=-1, which PostGIS would bind
        as SRID 0 and reject against the 4326 column."""
        element = from_shape(_SQUARE)
        assert element.srid == -1

        rebound = as_wgs84(element)

        assert rebound.srid == SRID_WGS_84
        assert rebound.data == from_shape(_SQUARE, srid=SRID_WGS_84).data

    def test_wgs84_element_is_returned_unchanged(self):
        element = from_shape(_SQUARE, srid=SRID_WGS_84)

        assert as_wgs84(element) is element

    def test_covers_expression_binds_srid_4326(self):
        geom = as_wgs84(from_shape(_SQUARE))
        stmt = select(Batiment.id).where(
            Batiment.site_id == uuid4(),
            ~func.ST_Covers(geom, Batiment.emprise),
        )

        sql = str(stmt.compile(dialect=postgresql.dialect()))

        assert "NOT ST_Covers(ST_GeomFromWKB(" in sql
        assert "4326" in sql
