"""Integration tests for the IS-870 enum convention migrations.

The enum-backed columns are plain VARCHAR since IS-796: the strings they
store must be member values of their Python enums (snake_case, name ==
value). The data normalization helpers are exercised on a scratch table
created inside the test transaction.
"""

import importlib.util
import json
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.enums.mandate_status import MandateStatusEnum
from app.enums.type_op import TypeOpEnum


DATA_MIGRATION_PATH = next(
    Path("app/migrations/versions").glob(
        "*_lowercase_usage_principal_and_pdl_unit_values_*.py"
    )
)
SCRATCH_TABLE = "tmp_enum_values_scratch"
SCRATCH_VIEW_TABLE = "tmp_saved_view_scratch"
SAVED_VIEW_DOCUMENTS = (
    {
        "entity": "site",
        "filters": [
            {"id": "1", "category": "Usage", "relation": "is", "value": "MAIRIE"},
            {
                "id": "2",
                "category": "Usages",
                "relation": "is_any_of",
                "value": ["ECOLE", "administratif", "LYCEE"],
            },
            {"id": "3", "category": "Nom", "relation": "contains", "value": "MAIRIE"},
            {"id": "4", "category": "Surface", "relation": "gt", "value": 100},
        ],
        "sort": [{"id": "s1", "category": "Usage", "direction": "asc"}],
    },
    {"entity": "site", "filters": [], "sort": []},
    {"sort": []},
)

COLUMN_TYPE = sa.text(
    """
    SELECT data_type
    FROM information_schema.columns
    WHERE table_name = :table_name AND column_name = :column_name
    """
)


def _load_data_migration():
    spec = importlib.util.spec_from_file_location("data_migration", DATA_MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_scratch_table(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            f"CREATE TABLE {SCRATCH_TABLE} "
            "(id serial PRIMARY KEY, usage_principal varchar(50), unit varchar(10))"
        )
    )
    connection.execute(
        sa.text(
            f"INSERT INTO {SCRATCH_TABLE} (usage_principal, unit) VALUES "
            "('ADMINISTRATIF', 'kWh'), ('ecole', 'L'), (NULL, 'kg'), ('AUTRES', 'm3')"
        )
    )


def _create_scratch_view_table(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            f"CREATE TABLE {SCRATCH_VIEW_TABLE} (id serial PRIMARY KEY, filters jsonb)"
        )
    )
    for document in SAVED_VIEW_DOCUMENTS:
        connection.execute(
            sa.text(
                f"INSERT INTO {SCRATCH_VIEW_TABLE} (filters) "
                "VALUES (CAST(:filters AS jsonb))"
            ),
            {"filters": json.dumps(document)},
        )


def _view_documents(connection: sa.Connection) -> list[dict]:
    return [
        row[0]
        for row in connection.execute(
            sa.text(f"SELECT filters FROM {SCRATCH_VIEW_TABLE} ORDER BY id")
        )
    ]


def _rows(connection: sa.Connection) -> list[tuple[str | None, str]]:
    return [
        tuple(row)
        for row in connection.execute(
            sa.text(f"SELECT usage_principal, unit FROM {SCRATCH_TABLE} ORDER BY id")
        )
    ]


@pytest.fixture
async def scratch_connection(integration_engine):
    async with integration_engine.connect() as conn:
        transaction = await conn.begin()
        await conn.run_sync(_create_scratch_table)
        await conn.run_sync(_create_scratch_view_table)
        try:
            yield conn
        finally:
            await transaction.rollback()


class TestStoredValuesMatchPythonMembers:
    @pytest.mark.parametrize(
        ("table_name", "column_name", "python_enum"),
        [
            ("organisme_public", "type_op", TypeOpEnum),
            ("pdl", "mandat_status", MandateStatusEnum),
        ],
    )
    async def test_varchar_column_stores_member_values(
        self, integration_engine, table_name, column_name, python_enum
    ):
        # GIVEN the migrated test database
        async with integration_engine.connect() as conn:
            # WHEN reading the column type and the distinct stored values
            data_type = (
                await conn.execute(
                    COLUMN_TYPE,
                    {"table_name": table_name, "column_name": column_name},
                )
            ).scalar_one()
            stored = (
                await conn.execute(
                    sa.text(f"SELECT DISTINCT {column_name} FROM {table_name}")
                )
            ).scalars()

        # THEN the column is a VARCHAR (no PostgreSQL enum type) and every
        # stored value is a Python member value (snake_case, name == value)
        assert data_type == "character varying"
        assert set(stored) <= {member.value for member in python_enum}
        assert all(member.name == member.value for member in python_enum)


class TestDataNormalizationHelpers:
    async def test_upgrade_helpers_lowercase_usages_and_rename_units(
        self, scratch_connection
    ):
        # GIVEN mixed-case usages and legacy unit spellings
        migration = _load_data_migration()

        # WHEN the upgrade helpers run on the scratch table
        await scratch_connection.run_sync(
            migration.lowercase_usage_principal, SCRATCH_TABLE
        )
        await scratch_connection.run_sync(
            migration.rename_unit_values, SCRATCH_TABLE, migration.UNIT_LABELS
        )

        # THEN usages are lowercase, NULL is kept, kWh/L are renamed, others untouched
        assert await scratch_connection.run_sync(_rows) == [
            ("administratif", "kwh"),
            ("ecole", "litre"),
            (None, "kg"),
            ("autres", "m3"),
        ]

    async def test_downgrade_helpers_restore_legacy_spellings(self, scratch_connection):
        # GIVEN a table already normalized by the upgrade helpers
        migration = _load_data_migration()
        await scratch_connection.run_sync(
            migration.lowercase_usage_principal, SCRATCH_TABLE
        )
        await scratch_connection.run_sync(
            migration.rename_unit_values, SCRATCH_TABLE, migration.UNIT_LABELS
        )
        reversed_pairs = tuple((new, old) for old, new in migration.UNIT_LABELS)

        # WHEN the downgrade helpers run
        await scratch_connection.run_sync(
            migration.uppercase_usage_principal, SCRATCH_TABLE
        )
        await scratch_connection.run_sync(
            migration.rename_unit_values, SCRATCH_TABLE, reversed_pairs
        )

        # THEN the legacy spellings are back
        assert await scratch_connection.run_sync(_rows) == [
            ("ADMINISTRATIF", "kWh"),
            ("ECOLE", "L"),
            (None, "kg"),
            ("AUTRES", "m3"),
        ]


class TestSavedViewUsageCodes:
    async def test_upgrade_helper_lowercases_usage_codes_in_filter_conditions(
        self, scratch_connection
    ):
        # GIVEN saved views whose filter conditions carry legacy usage codes
        migration = _load_data_migration()

        # WHEN the upgrade helper rewrites the saved view documents
        await scratch_connection.run_sync(
            migration.rewrite_saved_view_values,
            SCRATCH_VIEW_TABLE,
            migration.USAGE_CODE_LOWERCASING,
        )

        # THEN usage codes are lowercased (scalar and list values, table and map
        # categories), while the free-text "MAIRIE" of another category, the
        # number, the categories, the sort and the documents without conditions
        # are untouched
        documents = await scratch_connection.run_sync(_view_documents)
        conditions = documents[0]["filters"]
        assert conditions[0]["value"] == "mairie"
        assert conditions[1]["value"] == ["ecole", "administratif", "lycee"]
        assert conditions[2]["value"] == "MAIRIE"
        assert conditions[3]["value"] == 100
        assert [c["category"] for c in conditions] == [
            "Usage",
            "Usages",
            "Nom",
            "Surface",
        ]
        assert documents[0]["sort"] == SAVED_VIEW_DOCUMENTS[0]["sort"]
        assert documents[1:] == list(SAVED_VIEW_DOCUMENTS[1:])

    async def test_downgrade_helper_restores_uppercase_usage_codes(
        self, scratch_connection
    ):
        # GIVEN saved views already normalized by the upgrade helper
        migration = _load_data_migration()
        await scratch_connection.run_sync(
            migration.rewrite_saved_view_values,
            SCRATCH_VIEW_TABLE,
            migration.USAGE_CODE_LOWERCASING,
        )

        # WHEN the downgrade helper runs
        await scratch_connection.run_sync(
            migration.rewrite_saved_view_values,
            SCRATCH_VIEW_TABLE,
            migration.USAGE_CODE_UPPERCASING,
        )

        # THEN every usage code is back to its legacy spelling
        documents = await scratch_connection.run_sync(_view_documents)
        conditions = documents[0]["filters"]
        assert conditions[0]["value"] == "MAIRIE"
        assert conditions[1]["value"] == ["ECOLE", "ADMINISTRATIF", "LYCEE"]
        assert conditions[2]["value"] == "MAIRIE"
