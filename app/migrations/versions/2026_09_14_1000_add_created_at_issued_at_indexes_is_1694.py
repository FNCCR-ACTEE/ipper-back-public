"""add created_at / issued_at indexes for usage statistics

``GET /api/partner/v1/stats/activite`` filters ``audit_activity.created_at``
and ``sessions.issued_at`` on a date range for every aggregate; neither column
was indexed, so each query was a sequential scan.

Revision ID: 2026_09_14_1000
Revises: 2026_09_10_1600
Create Date: 2026-09-14 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_09_14_1000"
down_revision: str | None = "2026_09_10_1600"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        op.f("ix_audit_activity_created_at"), "audit_activity", ["created_at"]
    )
    op.create_index(op.f("ix_sessions_issued_at"), "sessions", ["issued_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_sessions_issued_at"), table_name="sessions")
    op.drop_index(op.f("ix_audit_activity_created_at"), table_name="audit_activity")
