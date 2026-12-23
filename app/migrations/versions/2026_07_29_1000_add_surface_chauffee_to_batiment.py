"""add batiment.surface_chauffee column

Adds a nullable ``surface_chauffee`` column on ``batiment``.

Business rules:
- surface_chauffee is optional (NULL = not filled in)
- 0 is normalized to NULL at input (same as surface_plancher)
- surface_chauffee must be <= surface_plancher when both are set
- surface_chauffee >= 0 when not NULL (CHECK constraint)

Revision ID: 2026_07_29_1000
Revises: 2026_07_28_1207
Create Date: 2026-07-29 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_07_29_1000"
down_revision: str | None = "2026_07_28_1207"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "batiment",
        sa.Column("surface_chauffee", sa.Float(), nullable=True),
    )
    op.create_check_constraint(
        "ck_batiment_surface_chauffee_positive",
        "batiment",
        "surface_chauffee IS NULL OR surface_chauffee >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_batiment_surface_chauffee_positive",
        "batiment",
        type_="check",
    )
    op.drop_column("batiment", "surface_chauffee")
