"""is-1843 site localized from parcelles only

Revision ID: 2026_10_05_1100
Revises: 2026_10_05_1000
Create Date: 2026-10-05 11:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_10_05_1100"
down_revision: str | None = "2026_10_05_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Data migration: a site is now considered localized (est_non_localise =
    # FALSE) as soon as it has a cadastral parcelle, whatever its address and
    # its emprise. Only the rows that actually change are rewritten.
    op.execute(
        """
        UPDATE site
        SET est_non_localise = NOT EXISTS (
            SELECT 1 FROM site_parcelle sp WHERE sp.site_id = site.id
        )
        WHERE est_non_localise IS DISTINCT FROM NOT EXISTS (
            SELECT 1 FROM site_parcelle sp WHERE sp.site_id = site.id
        )
        """
    )


def downgrade() -> None:
    # Restore the previous logic: site is localized only if it has an emprise
    # AND an address, either normalized (BAN) or typed manually. Only the rows
    # that actually change are rewritten.
    op.execute(
        """
        UPDATE site
        SET est_non_localise = NOT (
            emprise IS NOT NULL
            AND (adresse_principale_id IS NOT NULL OR adresse_manuelle IS NOT NULL)
        )
        WHERE est_non_localise IS DISTINCT FROM NOT (
            emprise IS NOT NULL
            AND (adresse_principale_id IS NOT NULL OR adresse_manuelle IS NOT NULL)
        )
        """
    )
