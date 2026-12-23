"""merge the adoption emails branch of main into develop #IS-2226

Revision ID: 2026_12_14_1700
Revises: 2026_12_11_1000, 2026_12_14_1150
Create Date: 2026-12-14 17:00:00.000000+01:00

``user_email_envoi`` was created on main (2026_12_11_1000), from a parent that
develop had already extended with its own chain. This revision joins the two
heads. It also sets the comments of the ``created_at`` / ``updated_at`` columns
of the table: they come from ``Base`` on develop (2026_12_10_1719 covered the
tables that existed then), and main could not carry them.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_12_14_1700"
down_revision: str | Sequence[str] | None = ("2026_12_11_1000", "2026_12_14_1150")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "user_email_envoi",
        "created_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        comment="Date et heure de création de la ligne (automatique).",
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
    )
    op.alter_column(
        "user_email_envoi",
        "updated_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        comment="Date et heure de dernière modification de la ligne (automatique).",
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
    )


def downgrade() -> None:
    op.alter_column(
        "user_email_envoi",
        "updated_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        comment=None,
        existing_comment=(
            "Date et heure de dernière modification de la ligne (automatique)."
        ),
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
    )
    op.alter_column(
        "user_email_envoi",
        "created_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        comment=None,
        existing_comment="Date et heure de création de la ligne (automatique).",
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
    )
