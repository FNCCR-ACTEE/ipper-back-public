"""feat(batiment): add siren_proprietaire column

Adds an optional `siren_proprietaire` column on `batiment` to store the SIREN
of the building's owner. The existing free-text `proprietaire` column is kept
unchanged. The new column is nullable; existing rows stay at NULL until
explicitly updated.

Revision ID: 2026_05_15_1700
Revises: 2026_05_13_1800
Create Date: 2026-05-15 17:00:00+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_05_15_1700"
down_revision: str | None = "2026_05_13_1800"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "batiment",
        sa.Column("siren_proprietaire", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("batiment", "siren_proprietaire")
