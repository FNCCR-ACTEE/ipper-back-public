"""is_2123_partner_owner_op

Revision ID: 2026_11_24_1500
Revises: 2026_11_22_1000
Create Date: 2026-11-24 15:00:00.000000+01:00

Splits partner API keys into two families. ``owner_op_id`` NULL keeps every
existing key an *internal* key with its current reach; a set value marks a key
owned by that OP's admins. ``commentaire`` is free text for the key managers and
``expiry_reminder_sent_at`` records the single J-30 reminder e-mail.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_24_1500"
down_revision: str | None = "2026_11_22_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("partner", sa.Column("commentaire", sa.Text(), nullable=True))
    op.add_column(
        "partner", sa.Column("owner_op_id", sa.String(length=9), nullable=True)
    )
    op.add_column(
        "partner",
        sa.Column("expiry_reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_partner_owner_op_id"), "partner", ["owner_op_id"], unique=False
    )
    op.create_foreign_key(
        op.f("partner_owner_op_id_fkey"),
        "partner",
        "organisme_public",
        ["owner_op_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("partner_owner_op_id_fkey"), "partner", type_="foreignkey")
    op.drop_index(op.f("ix_partner_owner_op_id"), table_name="partner")
    op.drop_column("partner", "expiry_reminder_sent_at")
    op.drop_column("partner", "owner_op_id")
    op.drop_column("partner", "commentaire")
