"""Constants for the Mapbox Vector Tile (MVT) carto endpoint."""

# Standard MVT tile extent (4096 units per tile side) and buffer (px) to
# avoid clipping features that straddle tile borders.
MVT_EXTENT = 4096
MVT_BUFFER = 64

MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"

# Tiles are org-scoped and served behind auth: `private` keeps them out of
# shared caches, which would otherwise serve one organisation's tiles to any
# requester hitting the same URL without re-checking permissions.
TILE_CACHE_CONTROL = "private, max-age=86400"

# OpenStreetMap-style tile scheme caps zoom at 22.
MAX_ZOOM = 22
