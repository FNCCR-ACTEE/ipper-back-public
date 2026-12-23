"""feat(site): add computed niveau_hpe column to site

Revision ID: 2026_04_01_1149
Revises: 2026_03_30_1800
Create Date: 2026-04-01 11:49:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_04_01_1149"
down_revision: str | None = "2026_03_30_1800"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Add the column
    op.add_column("site", sa.Column("niveau_hpe", sa.String(length=20), nullable=True))

    # Backfill existing sites from their buildings' HPE statuses
    op.execute(
        """
        UPDATE site SET niveau_hpe = sub.niveau_hpe
        FROM (
            SELECT
                s.id AS site_id,
                CASE
                    WHEN COUNT(b.id) = 0 THEN NULL
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'non_renseigne') > 0 THEN 'non_renseigne'
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'non_atteint') > 0 THEN 'non_atteint'
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'en_cours') > 0 THEN 'en_cours'
                    ELSE 'atteint'
                END AS niveau_hpe
            FROM site s
            LEFT JOIN batiment b ON b.site_id = s.id
            GROUP BY s.id
        ) sub
        WHERE site.id = sub.site_id;
        """
    )


def downgrade() -> None:
    op.drop_column("site", "niveau_hpe")
