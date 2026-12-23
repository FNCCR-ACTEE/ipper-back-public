"""add site.surface_plancher fallback column

Adds a nullable ``surface_plancher`` column on ``site``. This is a DB-only
fallback used by the ``surface_totale`` recompute logic: when no bâtiment of
the site has a surface plancher renseignée, ``surface_totale`` falls back to
this site-level value.

The column is not exposed nor editable through the API/UI.

No data migration is needed: the new logic is backward-compatible. For every
existing site ``surface_plancher`` defaults to NULL, so the recompute rules
produce the same ``surface_totale`` as before (0 for sites without bâtiments,
NULL for sites whose bâtiments all have a NULL surface, SUM otherwise).

Revision ID: 2026_07_28_1000
Revises: 2026_07_24_1007
Create Date: 2026-07-28 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_07_28_1000"
down_revision: str | None = "2026_07_24_1007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("site", sa.Column("surface_plancher", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("site", "surface_plancher")
