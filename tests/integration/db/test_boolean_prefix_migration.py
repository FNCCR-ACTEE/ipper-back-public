"""Integration tests for the boolean prefix migration helper.

The JSONB key rename is exercised on a scratch table created inside the test
transaction, so the real audit trail of the test database stays untouched.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa


MIGRATION_PATH = next(
    Path("app/migrations/versions").glob("*_prefix_boolean_columns_*.py")
)
SCRATCH_TABLE = "tmp_audit_scratch"


def _load_migration():
    spec = importlib.util.spec_from_file_location("boolean_migration", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_scratch_table(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            f"CREATE TABLE {SCRATCH_TABLE} (id serial PRIMARY KEY, old_values jsonb)"
        )
    )
    connection.execute(
        sa.text(
            f"INSERT INTO {SCRATCH_TABLE} (old_values) VALUES "
            """('{"est_verifie": false, "nom": "Mairie"}'::jsonb), """
            """('{"surface": 12}'::jsonb), """
            "(NULL)"
        )
    )


def _rows(connection: sa.Connection) -> list[dict | None]:
    return [
        row[0]
        for row in connection.execute(
            sa.text(f"SELECT old_values FROM {SCRATCH_TABLE} ORDER BY id")
        )
    ]


@pytest.fixture
async def scratch_connection(integration_engine):
    async with integration_engine.connect() as conn:
        transaction = await conn.begin()
        await conn.run_sync(_create_scratch_table)
        try:
            yield conn
        finally:
            await transaction.rollback()


class TestRenameJsonKey:
    async def test_renames_only_rows_holding_the_key(self, scratch_connection):
        # GIVEN audit payloads with and without the legacy key, and a NULL payload
        migration = _load_migration()

        # WHEN the key is renamed
        await scratch_connection.run_sync(
            migration.rename_json_key,
            SCRATCH_TABLE,
            "old_values",
            "est_verifie",
            "est_verifie",
        )

        # THEN the value moves under the new key, other rows are untouched
        assert await scratch_connection.run_sync(_rows) == [
            {"est_verifie": False, "nom": "Mairie"},
            {"surface": 12},
            None,
        ]

    async def test_rename_is_reversible(self, scratch_connection):
        # GIVEN a payload renamed by the upgrade
        migration = _load_migration()
        await scratch_connection.run_sync(
            migration.rename_json_key,
            SCRATCH_TABLE,
            "old_values",
            "est_verifie",
            "est_verifie",
        )

        # WHEN the downgrade rename runs
        await scratch_connection.run_sync(
            migration.rename_json_key,
            SCRATCH_TABLE,
            "old_values",
            "est_verifie",
            "est_verifie",
        )

        # THEN the legacy key is back
        assert (await scratch_connection.run_sync(_rows))[0] == {
            "est_verifie": False,
            "nom": "Mairie",
        }
