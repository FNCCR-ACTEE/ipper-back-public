"""merge the DJU referential and sessions INET heads

Revision ID: 2026_11_02_1200
Revises: 2026_10_29_1000, 2026_10_29_1100
Create Date: 2026-11-02 12:00:00.000000+01:00

"""

from collections.abc import Sequence


# revision identifiers, used by Alembic.
revision: str = "2026_11_02_1200"
down_revision: str | Sequence[str] | None = ("2026_10_29_1000", "2026_10_29_1100")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Merge point only: no schema change."""


def downgrade() -> None:
    """Merge point only: no schema change."""
