"""add backfill_completed_at to pdl_sync_state

Add the ``backfill_completed_at`` marker used by the weekly Enedis backfill
sweep to skip PDLs whose full history has already been ingested. Existing
rows whose last successful window spans at least 24 months can only come
from a full-history backfill (monthly syncs use a 6-month sliding window),
so they are marked as completed to keep the first post-deploy sweep small.

Revision ID: 2026_08_17_1000
Revises: 2026_08_14_1000
Create Date: 2026-08-17 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_17_1000"
down_revision: str | None = "2026_08_14_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pdl_sync_state",
        sa.Column("backfill_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE pdl_sync_state
        SET backfill_completed_at = last_success_at
        WHERE provider = 'enedis'
          AND last_success_at IS NOT NULL
          AND last_window_debut IS NOT NULL
          AND last_window_fin IS NOT NULL
          AND last_window_debut <= (last_window_fin - INTERVAL '24 months')
        """
    )


def downgrade() -> None:
    op.drop_column("pdl_sync_state", "backfill_completed_at")
