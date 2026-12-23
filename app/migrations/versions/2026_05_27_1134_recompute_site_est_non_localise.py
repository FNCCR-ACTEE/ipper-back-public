"""recompute_site_est_non_localise

Revision ID: 2026_05_27_1134
Revises: 2026_05_27_1100
Create Date: 2026-05-27 11:34:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_05_27_1134"
down_revision: str | None = "2026_05_27_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Data migration: remove the building check from site localization logic.
    # A site is now considered localized (est_non_localise = FALSE) if it has
    # an emprise AND a normalized address, regardless of its buildings' status.
    op.execute(
        """
        UPDATE site
        SET est_non_localise = CASE
            WHEN emprise IS NOT NULL AND adresse_principale_id IS NOT NULL THEN FALSE
            ELSE TRUE
        END
        """
    )


def downgrade() -> None:
    # Restore the previous logic: site is localized only if site AND all its
    # buildings have an emprise AND a normalized address.
    op.execute(
        """
        UPDATE site
        SET est_non_localise = CASE
            WHEN emprise IS NOT NULL
              AND adresse_principale_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM batiment
                WHERE batiment.site_id = site.id
                  AND (batiment.emprise IS NULL OR batiment.adresse_principale_id IS NULL)
              ) THEN FALSE
            ELSE TRUE
        END
        """
    )
