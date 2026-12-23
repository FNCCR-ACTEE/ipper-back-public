"""add emprise and centroide to organisme_public #is-1658

Revision ID: 2026_08_14_1000
Revises: 2026_08_11_1322
Create Date: 2026-08-14 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import geoalchemy2
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_14_1000"
down_revision: str | None = "2026_08_11_1322"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # OP-level geographic footprint (emprise) and its centroid, populated by the
    # data team so the front can center the sites map on the OP.
    op.add_column(
        "organisme_public",
        sa.Column(
            "emprise",
            geoalchemy2.types.Geometry(
                geometry_type="MULTIPOLYGON",
                srid=4326,
                dimension=2,
                from_text="ST_GeomFromEWKT",
                name="geometry",
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "organisme_public",
        sa.Column(
            "centroide",
            geoalchemy2.types.Geometry(
                geometry_type="POINT",
                srid=4326,
                dimension=2,
                from_text="ST_GeomFromEWKT",
                name="geometry",
            ),
            nullable=True,
        ),
    )
    # Explicit GiST index on the polygon footprint (spatial filters hit emprise,
    # not the point). IF NOT EXISTS mirrors idx_site_emprise / idx_batiment_emprise.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_organisme_public_emprise "
        "ON organisme_public USING gist (emprise)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_organisme_public_emprise")
    op.drop_column("organisme_public", "centroide")
    op.drop_column("organisme_public", "emprise")
