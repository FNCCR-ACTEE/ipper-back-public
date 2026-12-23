"""feat(demandes-acces): track recap email notification date

Add to demande_acces:
- notified_at: timestamp of inclusion in a recap email. Processed requests
  (accepted/refused) with a NULL notified_at are pending notification and
  will be picked up by the periodic recap task, which sends one digest email
  per user at fixed local time slots.

Backfill: already-processed requests received the legacy immediate
acceptance/refusal email at decision time, so they are marked as notified
(notified_at = processed_at). Without this backfill the first recap run
would re-notify the whole history.

Revision ID: 2026_09_14_1230
Revises: 2026_09_14_1000
Create Date: 2026-09-14 12:30:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_09_14_1230"
down_revision: str | None = "2026_09_14_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "demande_acces",
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE demande_acces
        SET notified_at = processed_at
        WHERE status IN ('accepted', 'refused')
        """
    )


def downgrade() -> None:
    op.drop_column("demande_acces", "notified_at")
