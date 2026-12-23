"""fix(data): normalize surface_plancher=0 to NULL

Business rule: surface_plancher=0 means "not filled in" (same as NULL).
This migration converts existing 0 values and recomputes site aggregates.

Revision ID: 2026_04_13_1000
Revises: 2026_04_10_1144
Create Date: 2026-04-13 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_04_13_1000"
down_revision: str | None = "2026_04_10_1144"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Convert surface_plancher=0 to NULL in batiment and zone tables
    op.execute(
        "UPDATE batiment SET surface_plancher = NULL WHERE surface_plancher = 0;"
    )
    op.execute("UPDATE zone SET surface_plancher = NULL WHERE surface_plancher = 0;")

    # Recompute site surface_totale and surfaces_manquantes
    op.execute("""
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
    """)

    # Add CHECK constraints to prevent 0 values at DB level
    op.create_check_constraint(
        "ck_batiment_surface_plancher_positive",
        "batiment",
        "surface_plancher > 0",
    )
    op.create_check_constraint(
        "ck_zone_surface_plancher_positive",
        "zone",
        "surface_plancher > 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_zone_surface_plancher_positive", "zone")
    op.drop_constraint("ck_batiment_surface_plancher_positive", "batiment")
