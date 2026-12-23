"""fix(data): round surface values to two decimal places

Business rule: surfaces must never carry more than 2 decimal
places. This migration rounds existing batiment.surface_plancher,
batiment.surface_chauffee and site.surface_plancher (fallback) values,
then recomputes site aggregates so surface_totale stays at 2 decimals.

Values whose rounding yields 0.00 are set to NULL for surface_plancher
(0 = not filled in, and the DB CHECK requires surface_plancher > 0).

Revision ID: 2026_08_05_1600
Revises: 2026_08_04_0946
Create Date: 2026-08-05 16:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_08_05_1600"
down_revision: str | None = "2026_08_04_0946"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # surface_plancher values rounding to 0.00 become NULL (business rule
    # 0 = not filled in; also required by ck_batiment_surface_plancher_positive)
    op.execute("""
        UPDATE batiment SET surface_plancher = NULL
        WHERE surface_plancher IS NOT NULL
          AND ROUND(surface_plancher::numeric, 2) = 0;
    """)
    op.execute("""
        UPDATE batiment
        SET surface_plancher = ROUND(surface_plancher::numeric, 2)::float8
        WHERE surface_plancher IS NOT NULL
          AND surface_plancher <> ROUND(surface_plancher::numeric, 2)::float8;
    """)

    # surface_chauffee: 0 is a valid value (no heated surface), only round
    op.execute("""
        UPDATE batiment
        SET surface_chauffee = ROUND(surface_chauffee::numeric, 2)::float8
        WHERE surface_chauffee IS NOT NULL
          AND surface_chauffee <> ROUND(surface_chauffee::numeric, 2)::float8;
    """)

    # site.surface_plancher fallback: same rules as batiment.surface_plancher
    op.execute("""
        UPDATE site SET surface_plancher = NULL
        WHERE surface_plancher IS NOT NULL
          AND ROUND(surface_plancher::numeric, 2) = 0;
    """)
    op.execute("""
        UPDATE site
        SET surface_plancher = ROUND(surface_plancher::numeric, 2)::float8
        WHERE surface_plancher IS NOT NULL
          AND surface_plancher <> ROUND(surface_plancher::numeric, 2)::float8;
    """)

    # Recompute site aggregates (same rules as
    # recompute_all_sites_computed_fields, SUM rounded to 2 decimals)
    op.execute("""
        UPDATE site SET
            surface_totale = sub.surface_totale,
            surfaces_manquantes = sub.surfaces_manquantes
        FROM (
            SELECT
                s.id AS site_id,
                CASE
                    WHEN COUNT(b.id) FILTER (WHERE b.surface_plancher IS NOT NULL) > 0 THEN
                        ROUND(SUM(b.surface_plancher)::numeric, 2)::float8
                    WHEN s.surface_plancher IS NOT NULL THEN
                        s.surface_plancher
                    WHEN COUNT(b.id) = 0 THEN
                        0
                    ELSE
                        NULL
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


def downgrade() -> None:
    # Data-only migration: the original precision is lost, nothing to restore
    pass
