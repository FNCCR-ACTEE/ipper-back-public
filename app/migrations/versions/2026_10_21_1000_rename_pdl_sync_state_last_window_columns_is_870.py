"""is-870 rename pdl_sync_state last_window columns with the _date suffix

Rename ``pdl_sync_state.last_window_debut`` / ``pdl_sync_state.last_window_fin``
to ``last_window_debut_date`` / ``last_window_fin_date``. Both columns are
plain ``DATE`` values (the bounds of the last provider sync window) and the
IPPER database convention requires a ``_date`` suffix or a ``date_`` prefix
on such columns.

A plain rename (no drop/create): the values are kept as they are, only
the writer in ``app.services.enedis_sync`` changes. No backfill to run.

Revision ID: 2026_10_21_1000
Revises: 2026_10_19_1535
Create Date: 2026-10-21 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1000"
down_revision: str | None = "2026_10_19_1535"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "pdl_sync_state", "last_window_debut", new_column_name="last_window_debut_date"
    )
    op.alter_column(
        "pdl_sync_state", "last_window_fin", new_column_name="last_window_fin_date"
    )


def downgrade() -> None:
    op.alter_column(
        "pdl_sync_state", "last_window_debut_date", new_column_name="last_window_debut"
    )
    op.alter_column(
        "pdl_sync_state", "last_window_fin_date", new_column_name="last_window_fin"
    )
