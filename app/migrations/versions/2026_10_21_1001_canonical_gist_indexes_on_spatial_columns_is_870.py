"""is-870 canonical GiST indexes on spatial columns

Guarantee exactly one GiST index, named after the GeoAlchemy2 convention
``idx_{table}_{column}``, on every geometry column:

- ``adresse.position`` and ``pdl.position`` had no migration at all. The
  indexes only existed on databases restored from historical dumps, under
  legacy names (``idx_adresses_ban_point``, ``idx_pdl_coordonnees_gps``);
  a database built from ``alembic upgrade head`` had none.
- ``site.emprise``, ``batiment.emprise`` and ``organisme_public.emprise``
  got their canonical index through ``CREATE INDEX IF NOT EXISTS`` while a
  legacy-named one (``idx_sites_inventaire_shape``, ``idx_batiments_shape``)
  could already exist, leaving two GiST indexes on the same column.

For each column: keep the canonical index when present and drop the other
GiST duplicates; otherwise rename the single legacy index (catalog-only,
instant); otherwise create it. Alembic autogenerate ignores ``idx_*``
indexes on geometry tables (see ``include_object`` in
``app/db/alembic_filters.py``), so the models need no change.

Downgrade drops only the two indexes this revision is the first to
provide (``idx_adresse_position``, ``idx_pdl_position``); renamed legacy
indexes keep their canonical name.

Revision ID: 2026_10_21_1001
Revises: 2026_10_21_1000
Create Date: 2026-10-21 10:01:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1001"
down_revision: str | None = "2026_10_21_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPATIAL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("adresse", "position"),
    ("pdl", "position"),
    ("site", "emprise"),
    ("batiment", "emprise"),
    ("organisme_public", "emprise"),
)

# Single-column GiST indexes of the public schema on a given column.
_GIST_INDEXES_ON_COLUMN = sa.text(
    """
    SELECT i.relname
    FROM pg_index ix
    JOIN pg_class t ON t.oid = ix.indrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    JOIN pg_class i ON i.oid = ix.indexrelid
    JOIN pg_am am ON am.oid = i.relam
    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ix.indkey[0]
    WHERE n.nspname = 'public'
      AND t.relname = :table
      AND a.attname = :column
      AND am.amname = 'gist'
      AND ix.indnkeyatts = 1
    ORDER BY i.relname
    """
)


def _canonical_index_name(table: str, column: str) -> str:
    return f"idx_{table}_{column}"


def ensure_canonical_gist_index(
    connection: sa.Connection, table: str, column: str
) -> None:
    """Leave exactly one GiST index named ``idx_{table}_{column}`` on the column."""
    canonical = _canonical_index_name(table, column)
    existing = (
        connection.execute(_GIST_INDEXES_ON_COLUMN, {"table": table, "column": column})
        .scalars()
        .all()
    )
    if canonical in existing:
        duplicates = [name for name in existing if name != canonical]
    elif existing:
        legacy, *duplicates = existing
        connection.execute(sa.text(f'ALTER INDEX "{legacy}" RENAME TO "{canonical}"'))
    else:
        duplicates = []
        connection.execute(
            sa.text(f'CREATE INDEX "{canonical}" ON "{table}" USING gist ("{column}")')
        )
    for name in duplicates:
        connection.execute(sa.text(f'DROP INDEX "{name}"'))


def upgrade() -> None:
    connection = op.get_bind()
    for table, column in SPATIAL_COLUMNS:
        ensure_canonical_gist_index(connection, table, column)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_pdl_position")
    op.execute("DROP INDEX IF EXISTS idx_adresse_position")
