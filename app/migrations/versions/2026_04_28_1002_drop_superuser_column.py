"""refactor(authorization): drop superuser column from users table

Authorization is now 100% role-based via global roles (ipper_editor,
ipper_admin). The superuser boolean flag is no longer used.

Revision ID: 2026_04_28_1002
Revises: 2026_04_28_1001
Create Date: 2026-04-28 10:02:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_04_28_1002"
down_revision: str | None = "2026_04_28_1001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("users", "superuser")


def downgrade() -> None:
    op.add_column(
        "users",
        sa.Column("superuser", sa.Boolean(), nullable=False, server_default="false"),
    )
