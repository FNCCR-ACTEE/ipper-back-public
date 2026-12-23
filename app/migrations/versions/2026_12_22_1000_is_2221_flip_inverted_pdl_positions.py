"""fix(pdl): swap back PDL positions stored as [latitude, longitude]

The PDL form sent its GeoJSON coordinates as [latitude, longitude] instead of
[longitude, latitude], so the positions it created land in the Indian Ocean
(longitude between 41 and 52, latitude between -6 and 10). This migration
swaps the coordinates of those points only.

The bounding box is narrow enough to leave untouched every correct position,
Mayotte included (longitude ~45 but latitude ~-12.8), and a second run finds
nothing to change: once swapped, the longitude falls between -6 and 10.

Revision ID: 2026_12_22_1000
Revises: 2026_12_15_1203
Create Date: 2026-12-22 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_22_1000"
down_revision: str | None = "2026_12_15_1203"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def flip_inverted_positions(connection: sa.Connection, table: str) -> None:
    """Swap the coordinates of the points of ``table.position`` stored as [lat, lon]."""
    connection.execute(
        sa.text(
            f"UPDATE {table} SET position = ST_FlipCoordinates(position) "
            "WHERE position IS NOT NULL "
            "AND ST_X(position) BETWEEN 41 AND 52 "
            "AND ST_Y(position) BETWEEN -6 AND 10"
        )
    )


def upgrade() -> None:
    flip_inverted_positions(op.get_bind(), "pdl")


def downgrade() -> None:
    # Data-only migration: once swapped, the fixed rows can no longer be told
    # apart from the positions that were already correct
    pass
