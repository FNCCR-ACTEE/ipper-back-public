"""Carto vector tile endpoint (IS-1264).

Serves Mapbox Vector Tiles per layer so the front (MapLibre) can render the
map incrementally instead of loading the whole inventory as GeoJSON. The tile
itself is built in PostGIS by the carto service; this controller only handles
the HTTP concerns: tile-coordinate validation, authorization, and cache headers.
"""

import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import GEOJSON_MEDIA_TYPE
from app.constants.mvt import MAX_ZOOM, MVT_MEDIA_TYPE, TILE_CACHE_CONTROL
from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.carto import (
    CartoTileParams,
    SitePointsCollectionResponse,
    SiteSearchItemResponse,
    SiteSearchParams,
)
from app.schemas.pagination import ListResponse
from app.services import (
    carto as carto_service,
    site_search as site_search_service,
)
from app.services.authorization import authorize
from app.services.carto import CartoLayer


router = APIRouter(prefix="/carto", dependencies=[Depends(current_user_dependency)])


@router.get(
    "/tiles/{layer}/{z}/{x}/{y}.mvt",
    summary="Get a vector tile",
    description=(
        "Returns a Mapbox Vector Tile (MVT) for the given layer and tile "
        "coordinates, generated in PostGIS via ST_AsMVT. Only features of "
        "the organisation given by `opId` are included."
    ),
    responses={
        200: {"description": "Vector tile", "content": {MVT_MEDIA_TYPE: {}}},
        204: {"description": "Empty tile (no feature in bounds)"},
        422: {
            "description": (
                "Invalid layer or tile coordinates, or opId missing/unknown/"
                "not accessible to the current user"
            )
        },
    },
    status_code=200,
)
async def get_vector_tile(
    layer: CartoLayer,
    params: Annotated[CartoTileParams, Query()],
    z: int = Path(ge=0, le=MAX_ZOOM, description="Zoom level"),
    x: int = Path(ge=0, description="Tile column"),
    y: int = Path(ge=0, description="Tile row"),
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> Response:
    # At zoom z the grid is 2^z tiles per axis, so valid indices are 0..2^z-1.
    max_index = (1 << z) - 1
    if x > max_index or y > max_index:
        return Response(status_code=422)

    tile = await carto_service.get_vector_tile(db, layer, z, x, y, params.op_id)
    if tile is None:
        return Response(status_code=204)

    # SHA-1 used only as a cache key (ETag), not for security.
    etag = f'"{hashlib.sha1(tile, usedforsecurity=False).hexdigest()}"'
    return Response(
        content=tile,
        media_type=MVT_MEDIA_TYPE,
        headers={"Cache-Control": TILE_CACHE_CONTROL, "ETag": etag},
    )


@router.get(
    "/sites/points",
    summary="Get site centroids as GeoJSON for map clustering",
    description=(
        "Returns a GeoJSON FeatureCollection with one POINT per localised "
        "site (ST_PointOnSurface of its emprise, WGS84). Feeds MapLibre GL "
        "native clustering. Only sites of the organisation given by `opId` "
        "are included; sites without an emprise are omitted."
    ),
    response_model=SitePointsCollectionResponse,
    responses={
        200: {
            "description": "FeatureCollection of site points",
            "content": {GEOJSON_MEDIA_TYPE: {}},
        },
        422: {"description": "opId missing/unknown/not accessible"},
    },
    status_code=200,
)
async def get_sites_points(
    params: Annotated[CartoTileParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> Response:
    collection = await carto_service.get_sites_points(db, params.op_id)
    # The dict is already RFC 7946 shaped; serialise it directly so the
    # geo+json media type, ETag and cache headers are set explicitly (same
    # shape as the MVT tile response).
    body = json.dumps(collection, separators=(",", ":")).encode()
    etag = f'"{hashlib.sha1(body, usedforsecurity=False).hexdigest()}"'
    return Response(
        content=body,
        media_type=GEOJSON_MEDIA_TYPE,
        headers={"Cache-Control": TILE_CACHE_CONTROL, "ETag": etag},
    )


@router.get(
    "/sites/search",
    summary="Autocomplete sites for the map search box",
    description=(
        "Returns the sites of the organisation given by `opId` whose name, "
        "main address or attached PDL number matches `q`, already ranked: "
        "name matches first, then address matches, then PDL matches; within "
        "a group the earlier the match in the text the higher the site, ties "
        "by name. Every typed word must start a word of the same field, in "
        "any order; case, accents and French linking words are ignored; for "
        "PDLs `q`, blanks removed, must be a prefix of the number. A `q` "
        "without any letter or digit returns an empty list. A site appears "
        "once, with its best match. Active map filters (`usages`, `typesEnergie`, "
        "`surfaceMin`, `surfaceMax`) restrict the candidates. At most "
        f"{site_search_service.MAX_RESULTS} results."
    ),
    response_model=ListResponse[SiteSearchItemResponse],
    responses={
        200: {"description": "Matching sites, ranked"},
        422: {
            "description": (
                "`q` shorter than 2 characters, invalid filter value, or opId "
                "missing/unknown/not accessible to the current user"
            )
        },
    },
    status_code=200,
)
async def search_sites(
    params: Annotated[SiteSearchParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[SiteSearchItemResponse]:
    items = await site_search_service.search_sites(db, params)
    return ListResponse[SiteSearchItemResponse](items=items, total=len(items))
