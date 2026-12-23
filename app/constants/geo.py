SRID_WGS_84 = 4326
SRID_LAMBERT_93 = 2154

CRS_WGS_84 = f"EPSG:{SRID_WGS_84}"
CRS_LAMBERT_93 = f"EPSG:{SRID_LAMBERT_93}"

# Web Mercator, the projection MapLibre vector tiles are expressed in.
SRID_WEB_MERCATOR = 3857

# RFC 7946 media type for GeoJSON payloads (site-points clustering endpoint).
GEOJSON_MEDIA_TYPE = "application/geo+json"
