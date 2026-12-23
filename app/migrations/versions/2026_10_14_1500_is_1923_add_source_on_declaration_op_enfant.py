"""is-1923 add source on declaration_op_enfant

Revision ID: 2026_10_14_1500
Revises: 2026_10_05_1100
Create Date: 2026-10-14 15:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_14_1500"
down_revision: str | None = "2026_10_05_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Origin of the declared children list (see DeclarationOpEnfantSourceEnum).
    # Existing declarations were all confirmed on the Banatic list.
    op.add_column(
        "declaration_op_enfant",
        sa.Column(
            "source",
            sa.String(length=32),
            server_default="banatic",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("declaration_op_enfant", "source")
