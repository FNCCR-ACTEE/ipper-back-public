"""is_2115_partner_rate_limit_window

Revision ID: 2026_11_25_1000
Revises: 2026_11_24_1500
Create Date: 2026-11-25 10:00:00.000000+01:00

Per-key rate limiting of the partner API: one counter row per ``(partner,
minute)``, upserted on every request and shared by every API pod. Rows are
disposable, dropped after one day by the ``purge_audit_logs`` worker task; the
index on ``window_started_at`` serves that purge.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_25_1000"
down_revision: str | None = "2026_11_24_1500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "partner_rate_limit_window",
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ["partner_id"],
            ["partner.id"],
            name=op.f("partner_rate_limit_window_partner_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "partner_id",
            "window_started_at",
            name=op.f("partner_rate_limit_window_pkey"),
        ),
    )
    op.create_index(
        "ix_partner_rate_limit_window_window_started_at",
        "partner_rate_limit_window",
        ["window_started_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_partner_rate_limit_window_window_started_at",
        table_name="partner_rate_limit_window",
    )
    op.drop_table("partner_rate_limit_window")
