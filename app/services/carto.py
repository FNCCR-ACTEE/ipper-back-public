"""Carto (vector tiles) service backed by PostGIS ST_AsMVT.

Builds and runs the MVT query for the map view (IS-1264). Tiles are produced
entirely in PostgreSQL and scoped to a single organisation. The controller
owns the HTTP concerns (ETag, cache headers); this module only returns the
raw tile bytes.
"""

from dataclasses import dataclass
import enum

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import SRID_WEB_MERCATOR, SRID_WGS_84
from app.constants.mvt import MVT_BUFFER, MVT_EXTENT


class CartoLayer(str, enum.Enum):
    """Vector tile layers exposed by the carto endpoint."""

    sites = "sites"
    batiments = "batiments"


@dataclass(frozen=True)
class LayerConfig:
    """Mapping from a public layer name to its physical table.

    Kept as a constant whitelist: table and column names are never derived
    from request input, so they cannot be used for SQL injection. Only the
    z/x/y integers and op_id are bound as query parameters.
    """

    table: str
    geom_column: str
    id_expression: str
    extra_properties: tuple[str, ...]
    # SQL fragment restricting rows to the :op_id organisation, and to what
    # the map can show.
    scope_filter: str


# `extra_properties` entries are raw SQL expressions (constant whitelist, never
# derived from input). PostGIS enum columns (USER-DEFINED types) must be cast to
# ::text — ST_AsMVT cannot serialize a custom enum type and would raise otherwise.
LAYER_CONFIGS: dict[CartoLayer, LayerConfig] = {
    CartoLayer.sites: LayerConfig(
        table="site",
        geom_column="emprise",
        id_expression="id::text",
        extra_properties=(
            "nom",
            "usage_principal::text",
            "surface_totale",
            "est_verifie",
        ),
        scope_filter="t.op_id = :op_id",
    ),
    CartoLayer.batiments: LayerConfig(
        table="batiment",
        geom_column="emprise",
        id_expression="id::text",
        extra_properties=(
            "nom",
            "site_id::text",
            "usage_principal::text",
            "surface_plancher",
            "annee_construction",
            "niveau_hpe::text",
        ),
        # A batiment is shown only when its site is: a site without emprise is
        # absent from the sites layer, so its batiments would float on the map
        # with no site around them. The est_non_localise flag is deliberately
        # not used: a site can have a parcelle, hence be localized, while the
        # referentiel holds no geometry for it.
        scope_filter=(
            "EXISTS (SELECT 1 FROM site s WHERE s.id = t.site_id"
            " AND s.op_id = :op_id AND s.emprise IS NOT NULL)"
        ),
    ),
}


def _build_tile_query(layer: CartoLayer, config: LayerConfig) -> str:
    """Build the ST_AsMVT query for a layer from its constant config.

    The final SELECT must read from `mvtgeom` directly; wrapping ST_AsMVT in
    a sub-select (e.g. for count/length) raises "missing FROM-clause entry".
    """
    property_columns = ", ".join(
        (f"{config.id_expression} AS id", *config.extra_properties)
    )
    transformed_geom = f"ST_Transform(t.{config.geom_column}, {SRID_WEB_MERCATOR})"

    # The spatial filter compares the stored geometry (WGS84/4326) against the
    # tile envelope transformed back to 4326, using the `&&` bbox operator. This
    # is what lets the GiST index on the geometry column be used: wrapping the
    # column in ST_Transform(...) inside the WHERE makes the index unusable and
    # forces a full sequential scan (measured ~57x-213x slower at z14 on the
    # dev dataset). Only the matched rows are reprojected to 3857 for output.
    return f"""
        WITH bounds AS (
            SELECT
                ST_TileEnvelope(:z, :x, :y) AS geom_3857,
                ST_Transform(ST_TileEnvelope(:z, :x, :y), {SRID_WGS_84})
                    AS geom_4326
        ),
        mvtgeom AS (
            SELECT
                ST_AsMVTGeom(
                    {transformed_geom},
                    bounds.geom_3857,
                    {MVT_EXTENT},
                    {MVT_BUFFER},
                    true
                ) AS geom,
                {property_columns}
            FROM {config.table} t, bounds
            WHERE t.{config.geom_column} IS NOT NULL
              AND t.{config.geom_column} && bounds.geom_4326
              AND {config.scope_filter}
        )
        SELECT ST_AsMVT(mvtgeom.*, '{layer.value}', {MVT_EXTENT}, 'geom')
        FROM mvtgeom
    """


async def get_vector_tile(
    db: AsyncSession,
    layer: CartoLayer,
    z: int,
    x: int,
    y: int,
    op_id: str,
) -> bytes | None:
    """Return the MVT tile bytes for a layer, or None if the tile is empty.

    Only features of the organisation given by `op_id` are included.
    """
    config = LAYER_CONFIGS[layer]
    query = _build_tile_query(layer, config)

    result = await db.execute(text(query), {"z": z, "x": x, "y": y, "op_id": op_id})
    tile: bytes | None = result.scalar()

    if not tile:
        return None
    return bytes(tile)


def _build_sites_points_query() -> str:
    """Build the FeatureCollection query for site centroids of one org.

    The whole GeoJSON FeatureCollection is assembled in PostGIS and returned
    as a single JSON value (SQL-first, like the MVT query). MapLibre native
    clustering needs a GeoJSON point source, so each site's MULTIPOLYGON
    emprise is reduced to a representative point with ST_PointOnSurface, which
    is guaranteed to lie inside the polygon (unlike ST_Centroid, which can
    fall outside a concave or multipart geometry). Coordinates are emitted in
    WGS84 (4326) as GeoJSON [lon, lat].

    Only :op_id is bound; table and column names are literals (same
    SQL-injection safety rule as LAYER_CONFIGS). The `emprise IS NOT NULL`
    predicate keeps the GiST index usable and implicitly drops non-localised
    sites (they carry no emprise). Property keys are emitted already in
    camelCase so the returned dict matches the API convention without pydantic.
    """
    return """
        WITH features AS (
            SELECT json_build_object(
                'type', 'Feature',
                'geometry', ST_AsGeoJSON(ST_PointOnSurface(t.emprise))::json,
                'properties', json_build_object(
                    'id', t.id::text,
                    'nom', t.nom,
                    'usagePrincipal', t.usage_principal,
                    'surfaceTotale', t.surface_totale,
                    'estVerifie', t.est_verifie
                )
            ) AS feature
            FROM site t
            WHERE t.op_id = :op_id
              AND t.emprise IS NOT NULL
        )
        SELECT json_build_object(
            'type', 'FeatureCollection',
            'features', COALESCE(json_agg(features.feature), '[]'::json)
        )
        FROM features
    """


async def get_sites_points(db: AsyncSession, op_id: str) -> dict:
    """Return a GeoJSON FeatureCollection of site centroids for one org.

    Always returns a well-formed FeatureCollection; when the org has no
    localised site the `features` list is empty. Only sites of the
    organisation given by `op_id` are included.
    """
    query = _build_sites_points_query()
    result = await db.execute(text(query), {"op_id": op_id})
    collection: dict | None = result.scalar()
    # COALESCE guarantees a non-null features array, but guard defensively in
    # case the org has no matching row at all.
    return collection or {"type": "FeatureCollection", "features": []}
