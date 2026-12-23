"""recompute site surface_totale and surfaces_manquantes

Revision ID: 2026_03_11_1000
Revises: 2026_03_10_1115
Create Date: 2026-03-11 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_03_11_1000"
down_revision: str | None = "2026_03_10_1115"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Data migration: recompute surface_totale and surfaces_manquantes for all existing sites
    op.execute(
        """
        UPDATE site SET
            surface_totale = sub.surface_totale,
            surfaces_manquantes = sub.surfaces_manquantes
        FROM (
            SELECT
                s.id AS site_id,
                CASE
                    WHEN COUNT(b.id) = 0 THEN 0
                    ELSE SUM(b.surface_plancher)
                END AS surface_totale,
                CASE
                    WHEN COUNT(b.id) = 0 THEN NULL
                    ELSE COUNT(b.id) FILTER (WHERE b.surface_plancher IS NULL)
                END AS surfaces_manquantes
            FROM site s
            LEFT JOIN batiment b ON b.site_id = s.id
            GROUP BY s.id
        ) sub
        WHERE site.id = sub.site_id;
        """
    )


def downgrade() -> None:
    # No reversal needed: the previous migration handles dropping surfaces_manquantes,
    # and surface_totale values remain as-is (acceptable for downgrade).
    pass
