"""Integration tests for the canonical GiST index migration helper.

The helper is exercised on a scratch geometry table created inside the test
transaction, so the real spatial tables of the test database stay untouched.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa


MIGRATION_PATH = next(
    Path("app/migrations/versions").glob(
        "*_canonical_gist_indexes_on_spatial_columns_*.py"
    )
)
SCRATCH_TABLE = "tmp_gist_scratch"
CANONICAL = f"idx_{SCRATCH_TABLE}_geom"

GIST_INDEXES = sa.text(
    """
    SELECT indexname FROM pg_indexes
    WHERE tablename = :table AND indexdef ILIKE '%USING gist%'
    ORDER BY indexname
    """
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("gist_migration", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_scratch_table(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            f"CREATE TABLE {SCRATCH_TABLE} "
            "(id serial PRIMARY KEY, geom geometry(Point, 4326))"
        )
    )


def _gist_indexes(connection: sa.Connection) -> list[str]:
    return connection.execute(GIST_INDEXES, {"table": SCRATCH_TABLE}).scalars().all()


@pytest.fixture
async def scratch_connection(integration_engine):
    async with integration_engine.connect() as conn:
        transaction = await conn.begin()
        await conn.run_sync(_create_scratch_table)
        try:
            yield conn
        finally:
            await transaction.rollback()


class TestEnsureCanonicalGistIndex:
    async def test_creates_index_when_column_has_none(self, scratch_connection):
        # GIVEN a geometry column without any GiST index
        migration = _load_migration()
        assert await scratch_connection.run_sync(_gist_indexes) == []

        # WHEN the helper runs
        await scratch_connection.run_sync(
            migration.ensure_canonical_gist_index, SCRATCH_TABLE, "geom"
        )

        # THEN the canonical index exists
        assert await scratch_connection.run_sync(_gist_indexes) == [CANONICAL]

    async def test_renames_legacy_index(self, scratch_connection):
        # GIVEN a single GiST index under a legacy name
        migration = _load_migration()
        await scratch_connection.execute(
            sa.text(
                f"CREATE INDEX idx_legacy_point ON {SCRATCH_TABLE} USING gist (geom)"
            )
        )

        # WHEN the helper runs
        await scratch_connection.run_sync(
            migration.ensure_canonical_gist_index, SCRATCH_TABLE, "geom"
        )

        # THEN the legacy index now carries the canonical name, nothing was added
        assert await scratch_connection.run_sync(_gist_indexes) == [CANONICAL]

    async def test_drops_duplicates_when_canonical_exists(self, scratch_connection):
        # GIVEN the canonical index plus two legacy duplicates on the same column
        migration = _load_migration()
        for name in (CANONICAL, "idx_legacy_a", "idx_legacy_b"):
            await scratch_connection.execute(
                sa.text(f"CREATE INDEX {name} ON {SCRATCH_TABLE} USING gist (geom)")
            )

        # WHEN the helper runs
        await scratch_connection.run_sync(
            migration.ensure_canonical_gist_index, SCRATCH_TABLE, "geom"
        )

        # THEN only the canonical index remains
        assert await scratch_connection.run_sync(_gist_indexes) == [CANONICAL]

    async def test_is_idempotent(self, scratch_connection):
        # GIVEN the canonical index already in place
        migration = _load_migration()
        await scratch_connection.run_sync(
            migration.ensure_canonical_gist_index, SCRATCH_TABLE, "geom"
        )

        # WHEN the helper runs again
        await scratch_connection.run_sync(
            migration.ensure_canonical_gist_index, SCRATCH_TABLE, "geom"
        )

        # THEN the index set is unchanged
        assert await scratch_connection.run_sync(_gist_indexes) == [CANONICAL]
