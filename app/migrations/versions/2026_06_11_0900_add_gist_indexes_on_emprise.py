"""add gist indexes on site and batiment emprise #is-1264

Revision ID: 2026_06_11_0900
Revises: 2026_05_29_0959
Create Date: 2026-06-11 09:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_06_11_0900"
down_revision: str | None = "2026_05_29_0959"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The carto MVT endpoint filters tiles with `emprise && tile_envelope`,
    # which requires a GiST index to avoid a full sequential scan (measured
    # 57x-213x slower without it on the dev dataset, see
    # docs/carto-mvt-poc-conclusion.md). IF NOT EXISTS because some
    # environments already carry these indexes (created manually during the
    # IS-1265 spike, or restored from a dump that includes them).
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_site_emprise ON site USING gist (emprise)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_batiment_emprise "
        "ON batiment USING gist (emprise)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_site_emprise")
    op.execute("DROP INDEX IF EXISTS idx_batiment_emprise")
