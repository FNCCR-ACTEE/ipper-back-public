"""is_2115_audit_log_created_at_index

Revision ID: 2026_11_25_1500
Revises: 2026_11_25_1000
Create Date: 2026-11-25 15:00:00.000000+01:00

Indexes on ``created_at`` of the two technical audit logs, so the daily
retention purge (and the date filters of the admin screens) stop scanning
the whole tables.
"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_11_25_1500"
down_revision: str | None = "2026_11_25_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_audit_http_log_created_at",
        "audit_http_log",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_audit_sql_log_created_at",
        "audit_sql_log",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_audit_sql_log_created_at", table_name="audit_sql_log")
    op.drop_index("ix_audit_http_log_created_at", table_name="audit_http_log")
