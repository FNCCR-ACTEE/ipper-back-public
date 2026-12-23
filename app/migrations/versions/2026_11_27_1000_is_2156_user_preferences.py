"""is_2156_user_preferences

Revision ID: 2026_11_27_1000
Revises: 2026_11_25_1500
Create Date: 2026-11-27 10:00:00.000000+01:00

Display preferences of a user, persisted server side so they follow the account
from one browser to another: a flat ``{key: bool}`` JSONB bag owned by the
front, never read by the backend.

Existing accounts are backfilled with ``tutoBienvenueVu = true``: the welcome
tutorial is shown automatically to new users only, existing users reach it on
demand from the home page.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_27_1000"
down_revision: str | None = "2026_11_25_1500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "preferences",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.execute("""UPDATE users SET preferences = '{"tutoBienvenueVu": true}'::jsonb""")


def downgrade() -> None:
    op.drop_column("users", "preferences")
