"""is-1842 add adresse_manuelle on site and batiment

Revision ID: 2026_10_05_1000
Revises: 2026_09_16_1801
Create Date: 2026-10-05 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_05_1000"
down_revision: str | None = "2026_09_16_1801"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Free-text address typed by the user when no BAN address fits.
    op.add_column("site", sa.Column("adresse_manuelle", sa.Text(), nullable=True))
    op.add_column("batiment", sa.Column("adresse_manuelle", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("batiment", "adresse_manuelle")
    op.drop_column("site", "adresse_manuelle")
