"""backfill verification on off-platform imports

Revision ID: 2026_11_09_1000
Revises: 2026_11_05_1100
Create Date: 2026-11-09 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_11_09_1000"
down_revision: str | None = "2026_11_05_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The first version of the back-office import recorded its declarations
    # with a NULL verification_status, which hides them from the
    # verification queue and makes their detail answer 404. The import is now
    # recorded directly "verifie" by the importing admin: align the rows
    # already written, with the admin and the date of the import itself.
    # processed_at was always set by the import; declared_at is only a
    # safeguard so that no row ends up "verifie" without a date.
    op.execute(
        """
        UPDATE declaration_op_enfant
        SET verification_status = 'verifie',
            verified_by_id = declared_by_id,
            verified_at = COALESCE(processed_at, declared_at)
        WHERE source = 'import_ipper_hors_plateforme'
          AND verification_status IS NULL
        """
    )


def downgrade() -> None:
    # Nothing to undo: the backfilled rows cannot be told apart from the
    # imports recorded "verifie" by the application since then, and the
    # previous application version reads them without issue.
    pass
