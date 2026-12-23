from typing import Any, Literal, Self

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape
from pydantic import (
    ConfigDict,
    ModelWrapValidatorHandler,
    model_serializer,
    model_validator,
)
from pydantic_core.core_schema import (
    SerializationInfo,
    SerializerFunctionWrapHandler,
    ValidationInfo,
)
from shapely.geometry import (
    Point as ShapelyPoint,
    shape as shapely_shape,
)

from app.schemas.base import APIModel
from app.utils.geometry import convert_wkb_to_geojson


PointCoordinates = list[float] | tuple[float, float]


class Point(APIModel):
    """
    Represents a geographic Point.

    JSON side, in input and output, this model accepts/emits a GeoJSON
    Python side, it will emit a WKBElement.

    """

    type: Literal["Point"]
    coordinates: PointCoordinates
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "type": "Point",
                    "coordinates": [2.3522219, 48.856614],
                }
            ]
        }
    )

    def as_wkb(self) -> WKBElement:
        return from_shape(ShapelyPoint(list(self.coordinates)))

    @model_validator(mode="wrap")
    @classmethod
    def _import(
        cls,
        value: Any,
        handler: ModelWrapValidatorHandler[Self],
        info: ValidationInfo[Self],
    ) -> Self:
        if info.mode == "python":
            if isinstance(value, Point):
                return value
            return handler(convert_wkb_to_geojson(value))
        else:
            return handler(value)

    @model_serializer(mode="wrap")
    def _export(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo):
        if info.mode == "python":
            return self.as_wkb()
        else:
            return handler(self)


class MultiPolygon(APIModel):
    """
    Represents a geographic MultiPolygon.

    JSON side, in input and output, this model accepts/emits a GeoJSON
    Python side, it will emit a WKBElement.

    """

    type: Literal["MultiPolygon"]

    # There are 4 levels of lists:
    # A MultiPolygon is a list of Polygons
    # A Polygons is a list of linear rings
    #   the first linear ring represents the outer shape of the polygon
    #   the following linear rings represent holes within the polygon
    # A linear ring is a list of coordinates
    # A coordinate is a list/tuple of floats ( in WGS84: [longitude, latitude] )

    coordinates: list[list[list[PointCoordinates]]]
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [
                            [
                                [2.3522, 48.8566],
                                [2.3523, 48.8566],
                                [2.3523, 48.8567],
                                [2.3522, 48.8567],
                                [2.3522, 48.8566],
                            ]
                        ]
                    ],
                }
            ]
        }
    )

    def as_wkb(self) -> WKBElement:
        # Use shapely.geometry.shape() to parse GeoJSON directly
        # This handles the conversion from GeoJSON format to Shapely geometry
        geojson_dict = {"type": self.type, "coordinates": self.coordinates}
        shapely_geom = shapely_shape(geojson_dict)
        return from_shape(shapely_geom)

    @model_validator(mode="wrap")
    @classmethod
    def _import(
        cls,
        value: Any,
        handler: ModelWrapValidatorHandler[Self],
        info: ValidationInfo[Self],
    ) -> Self:
        if info.mode == "python":
            if isinstance(value, MultiPolygon):
                return value
            return handler(convert_wkb_to_geojson(value))
        else:
            return handler(value)

    @model_serializer(mode="wrap")
    def _export(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo):
        if info.mode == "python":
            return self.as_wkb()
        else:
            return handler(self)
