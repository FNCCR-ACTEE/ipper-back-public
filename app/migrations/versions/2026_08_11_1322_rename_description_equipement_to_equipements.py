"""rename description_equipement to description_equipements

Rename the ``description_equipement`` column on ``pdl_electricite`` to
``description_equipements`` so the API exposes it as
``descriptionEquipements`` (the frontend already expects the plural form).

Revision ID: 2026_08_11_1322
Revises: 2026_08_06_1430
Create Date: 2026-08-11 13:22:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_11_1322"
down_revision: str | None = "2026_08_06_1430"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "pdl_electricite",
        "description_equipement",
        new_column_name="description_equipements",
        existing_type=sa.String(length=500),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "pdl_electricite",
        "description_equipements",
        new_column_name="description_equipement",
        existing_type=sa.String(length=500),
        existing_nullable=True,
    )
