"""Integration tests for the ``referentiel_*`` tables created by the migration.

The migration creates them empty. These tests pin what the operational load
relies on and what ``alembic check`` compares: the physical shape (types,
nullability, the ``hauteur`` comment), the canonical names of the primary keys
and indexes, and the deliberate absence of audit columns and foreign keys.
"""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


REFERENTIEL_TABLES = (
    "referentiel_rnb",
    "referentiel_adresse",
    "referentiel_adresse_bdnb",
    "referentiel_parcelle",
)

# The tables of the first referentiel migration; referentiel_adresse_bdnb joined
# them in its own revision.
TABLES_OF_THE_FIRST_MIGRATION = (
    "referentiel_rnb",
    "referentiel_adresse",
    "referentiel_parcelle",
)

VERSIONS_DIR = Path(__file__).resolve().parents[3] / "app/migrations/versions"

MIGRATION_PATH = next(VERSIONS_DIR.glob("*_add_referentiel_tables.py"))

ADRESSE_BDNB_MIGRATION_PATH = next(
    VERSIONS_DIR.glob("*_add_referentiel_adresse_bdnb.py")
)


async def _columns(session: AsyncSession, table: str) -> dict[str, dict]:
    result = await session.execute(
        text(
            """
            SELECT column_name, data_type, udt_name, character_maximum_length,
                   is_nullable, col_description(a.attrelid, a.attnum) AS comment
            FROM information_schema.columns c
            JOIN pg_attribute a
              ON a.attrelid = (quote_ident(c.table_schema) || '.'
                               || quote_ident(c.table_name))::regclass
             AND a.attname = c.column_name
            WHERE c.table_schema = 'public' AND c.table_name = :table
            """
        ),
        {"table": table},
    )
    return {
        row.column_name: {
            "type": row.data_type,
            "udt_name": row.udt_name,
            "max_length": row.character_maximum_length,
            "nullable": row.is_nullable == "YES",
            "comment": row.comment,
        }
        for row in result
    }


async def _indexes(session_or_connection, table: str) -> dict[str, str]:
    """Index name → access method (works on a session or a connection)."""
    result = await session_or_connection.execute(
        text(
            """
            SELECT i.relname AS indexname, am.amname
            FROM pg_index ix
            JOIN pg_class t ON t.oid = ix.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_class i ON i.oid = ix.indexrelid
            JOIN pg_am am ON am.oid = i.relam
            WHERE n.nspname = 'public' AND t.relname = :table
            """
        ),
        {"table": table},
    )
    return {row.indexname: row.amname for row in result}


async def _geometry_columns(session: AsyncSession, table: str) -> dict[str, tuple]:
    """Column name → (geometry type, srid), as stored in the typmod."""
    result = await session.execute(
        text(
            """
            SELECT f_geometry_column, type, srid
            FROM geometry_columns
            WHERE f_table_schema = 'public' AND f_table_name = :table
            """
        ),
        {"table": table},
    )
    return {row.f_geometry_column: (row.type, row.srid) for row in result}


def _load_migration(path: Path = MIGRATION_PATH):
    spec = importlib.util.spec_from_file_location(
        f"referentiel_migration_{path.stem}", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_in_migration_context(connection, operation) -> None:
    """Apply one migration step on a plain connection (inside its transaction)."""
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        operation()


async def _relations(connection, table: str) -> list[str]:
    result = await connection.execute(
        text(
            "SELECT c.relname FROM pg_class c"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'public' AND c.relname = :name"
        ),
        {"name": table},
    )
    return result.scalars().all()


class TestTablesAreCreatedEmpty:
    @pytest.mark.parametrize("table", REFERENTIEL_TABLES)
    async def test_table_exists_and_holds_no_row(self, integration_db_session, table):
        """The migration is inert: it creates the structure, no row is loaded yet."""
        count = (
            await integration_db_session.execute(text(f"SELECT count(*) FROM {table}"))
        ).scalar_one()

        assert count == 0

    @pytest.mark.parametrize("table", REFERENTIEL_TABLES)
    async def test_audit_columns_are_absent(self, integration_db_session, table):
        """``Base`` injects created_at/updated_at; these tables must not have them
        (a restored dump has no such column and would drift from the model)."""
        columns = await _columns(integration_db_session, table)

        assert columns.keys().isdisjoint({"created_at", "updated_at"})

    @pytest.mark.parametrize("table", REFERENTIEL_TABLES)
    async def test_no_foreign_key_involves_the_table(
        self, integration_db_session, table
    ):
        """The dataset is replaced wholesale: no FK, in either direction."""
        result = await integration_db_session.execute(
            text(
                """
                SELECT conname FROM pg_constraint
                WHERE contype = 'f'
                  AND (conrelid = ('public.' || :table)::regclass
                       OR confrelid = ('public.' || :table)::regclass)
                """
            ),
            {"table": table},
        )

        assert result.scalars().all() == []


class TestReferentielRnbShape:
    async def test_columns(self, integration_db_session: AsyncSession):
        columns = await _columns(integration_db_session, "referentiel_rnb")

        assert set(columns) == {
            "rnb_id",
            "emprise",
            "position",
            "cle_interop_ban",
            "hauteur",
        }
        # An unbounded varchar on purpose: no constraint bounds the length.
        assert columns["rnb_id"]["type"] == "character varying"
        assert columns["rnb_id"]["max_length"] is None
        assert columns["rnb_id"]["nullable"] is False
        # text[], not varchar[]: ``data_type`` alone says only "ARRAY", so the
        # element type is asserted through ``udt_name`` (``_text``).
        assert columns["cle_interop_ban"]["type"] == "ARRAY"
        assert columns["cle_interop_ban"]["udt_name"] == "_text"
        assert columns["cle_interop_ban"]["nullable"] is False
        assert columns["hauteur"]["type"] == "integer"
        assert columns["hauteur"]["nullable"] is True

    async def test_hauteur_comment_survives(self, integration_db_session: AsyncSession):
        """The unit is not in the column name: only the comment states it."""
        columns = await _columns(integration_db_session, "referentiel_rnb")

        assert columns["hauteur"]["comment"] == "Hauteur du bâtiment, en centimètres."

    async def test_geometries_are_wgs84(self, integration_db_session: AsyncSession):
        geometries = await _geometry_columns(integration_db_session, "referentiel_rnb")

        assert geometries == {
            "emprise": ("MULTIPOLYGON", 4326),
            "position": ("POINT", 4326),
        }

    async def test_primary_key_is_canonical(self, integration_db_session: AsyncSession):
        result = await integration_db_session.execute(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'referentiel_rnb'::regclass AND contype = 'p'"
            )
        )

        assert result.scalars().all() == ["referentiel_rnb_pkey"]

    async def test_indexes_are_the_canonical_ones(self, integration_db_session):
        """The primary key, the two GeoAlchemy2 GiST indexes and the managed GIN one."""
        indexes = await _indexes(integration_db_session, "referentiel_rnb")

        assert indexes == {
            "referentiel_rnb_pkey": "btree",
            "idx_referentiel_rnb_emprise": "gist",
            "idx_referentiel_rnb_position": "gist",
            "idx_referentiel_rnb_cle_interop_ban": "gin",
        }

    async def test_the_gin_index_covers_the_ban_keys(self, integration_db_session):
        """It covers ``cle_interop_ban``: a GIN index on another column, or on
        another access method, would not match what the model declares."""
        definition = (
            await integration_db_session.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE indexname = 'idx_referentiel_rnb_cle_interop_ban'"
                )
            )
        ).scalar_one()

        assert "USING gin" in definition
        assert "(cle_interop_ban)" in definition


class TestReferentielAdresseShape:
    async def test_columns(self, integration_db_session: AsyncSession):
        columns = await _columns(integration_db_session, "referentiel_adresse")

        assert set(columns) == {
            "cle_interop_ban",
            "numero",
            "rep",
            "nom_voie",
            "code_postal",
            "code_insee",
            "nom_commune",
            "nom_ld",
            "position",
        }
        assert columns["cle_interop_ban"]["type"] == "character varying"
        assert columns["cle_interop_ban"]["max_length"] == 30
        assert columns["cle_interop_ban"]["nullable"] is False
        for name in ("code_postal", "code_insee", "nom_commune"):
            assert columns[name]["type"] == "text"
            assert columns[name]["nullable"] is False
        for name in ("numero", "rep", "nom_voie", "nom_ld", "position"):
            assert columns[name]["nullable"] is True

    async def test_position_is_nullable_and_spatial(self, integration_db_session):
        geometries = await _geometry_columns(
            integration_db_session, "referentiel_adresse"
        )

        assert geometries == {"position": ("POINT", 4326)}

    async def test_indexes_are_the_canonical_ones(self, integration_db_session):
        indexes = await _indexes(integration_db_session, "referentiel_adresse")

        assert indexes == {
            "referentiel_adresse_pkey": "btree",
            "idx_referentiel_adresse_position": "gist",
        }


class TestReferentielAdresseBdnbShape:
    async def test_columns(self, integration_db_session: AsyncSession):
        """GIVEN the migrated database
        WHEN the columns of ``referentiel_adresse_bdnb`` are read
        THEN they are the ten of the merge, with their types and nullability."""
        columns = await _columns(integration_db_session, "referentiel_adresse_bdnb")

        assert set(columns) == {
            "cle_interop_ban",
            "numero",
            "rep",
            "nom_voie",
            "code_postal",
            "code_insee",
            "nom_commune",
            "nom_ld",
            "lon",
            "lat",
        }
        assert columns["cle_interop_ban"]["type"] == "character varying"
        assert columns["cle_interop_ban"]["max_length"] == 30
        assert columns["cle_interop_ban"]["nullable"] is False
        for name in ("code_postal", "code_insee", "nom_commune"):
            assert columns[name]["type"] == "text"
            assert columns[name]["nullable"] is False
        for name in ("numero", "rep", "nom_voie", "nom_ld", "lon", "lat"):
            assert columns[name]["nullable"] is True
        assert columns["numero"]["type"] == "integer"
        for name in ("rep", "nom_voie", "nom_ld"):
            assert columns[name]["type"] == "text"
        for name in ("lon", "lat"):
            assert columns[name]["type"] == "double precision"

    async def test_table_and_columns_are_commented(
        self, integration_db_session: AsyncSession
    ):
        """GIVEN the migrated database
        WHEN the comments of the table are read
        THEN the table and every column carry one."""
        columns = await _columns(integration_db_session, "referentiel_adresse_bdnb")
        table_comment = (
            await integration_db_session.execute(
                text("SELECT obj_description('referentiel_adresse_bdnb'::regclass)")
            )
        ).scalar_one()

        assert table_comment
        for name, column in columns.items():
            assert column["comment"], name

    async def test_primary_key_is_canonical(self, integration_db_session: AsyncSession):
        """GIVEN the migrated database
        WHEN the constraints of the table are listed
        THEN the primary key carries its canonical name."""
        result = await integration_db_session.execute(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'referentiel_adresse_bdnb'::regclass "
                "AND contype = 'p'"
            )
        )

        assert result.scalars().all() == ["referentiel_adresse_bdnb_pkey"]

    async def test_no_spatial_index(self, integration_db_session: AsyncSession):
        """GIVEN the migrated database
        WHEN the indexes of the table are listed
        THEN the primary key is the only one: the coordinates are plain floats
        compared numerically by the merge."""
        assert await _indexes(integration_db_session, "referentiel_adresse_bdnb") == {
            "referentiel_adresse_bdnb_pkey": "btree"
        }

    async def test_table_is_not_spatial(self, integration_db_session: AsyncSession):
        """GIVEN the migrated database
        WHEN the PostGIS metadata of the table is read
        THEN no geometry column is registered."""
        assert (
            await _geometry_columns(integration_db_session, "referentiel_adresse_bdnb")
            == {}
        )


class TestReferentielParcelleShape:
    async def test_columns(self, integration_db_session: AsyncSession):
        columns = await _columns(integration_db_session, "referentiel_parcelle")

        assert set(columns) == {"reference_cadastrale", "emprise"}
        assert columns["reference_cadastrale"]["max_length"] == 255
        assert columns["reference_cadastrale"]["nullable"] is False
        assert columns["emprise"]["nullable"] is True

    async def test_geometries_are_wgs84(self, integration_db_session):
        geometries = await _geometry_columns(
            integration_db_session, "referentiel_parcelle"
        )

        assert geometries == {"emprise": ("MULTIPOLYGON", 4326)}

    async def test_indexes_are_the_canonical_ones(self, integration_db_session):
        indexes = await _indexes(integration_db_session, "referentiel_parcelle")

        assert indexes == {
            "referentiel_parcelle_pkey": "btree",
            "idx_referentiel_parcelle_emprise": "gist",
        }


class TestDowngrade:
    """``downgrade()`` drops the three tables, and their indexes with them.

    Exercised inside a transaction that is rolled back afterwards: the migration
    itself creates and drops the three tables and their eight indexes, and the
    rollback restores the schema the migration chain built (PostgreSQL DDL is
    transactional). Each xdist worker owns its own test database, so the locks
    taken here are never seen by another worker.
    """

    async def test_upgrade_then_downgrade_round_trips(self, integration_engine):
        migration = _load_migration()

        async with integration_engine.connect() as connection:
            transaction = await connection.begin()
            try:
                # GIVEN a database without the referentiel_* tables
                await connection.execute(
                    text(
                        "DROP TABLE referentiel_parcelle, referentiel_adresse,"
                        " referentiel_rnb"
                    )
                )
                assert await _relations(connection, "referentiel_rnb") == []

                # WHEN the migration is applied
                await connection.run_sync(_run_in_migration_context, migration.upgrade)

                # THEN the tables and their four indexes are back
                assert await _relations(connection, "referentiel_rnb") == [
                    "referentiel_rnb"
                ]
                assert await _indexes(connection, "referentiel_rnb") == {
                    "referentiel_rnb_pkey": "btree",
                    "idx_referentiel_rnb_emprise": "gist",
                    "idx_referentiel_rnb_position": "gist",
                    "idx_referentiel_rnb_cle_interop_ban": "gin",
                }

                # WHEN it is rolled back
                await connection.run_sync(
                    _run_in_migration_context, migration.downgrade
                )

                # THEN the three tables are gone
                for table in TABLES_OF_THE_FIRST_MIGRATION:
                    assert await _relations(connection, table) == []
            finally:
                await transaction.rollback()

        # the rollback left the real schema as the migration chain built it
        async with integration_engine.connect() as connection:
            for table in REFERENTIEL_TABLES:
                assert await _relations(connection, table) == [table]


class TestAdresseBdnbMigration:
    """``downgrade()`` drops ``referentiel_adresse_bdnb``, its primary key with it.

    Same transactional rollback as the migration above: the schema the chain
    built is the one the other tests read.
    """

    async def test_upgrade_then_downgrade_round_trips(self, integration_engine):
        """GIVEN a database without the BDNB address table
        WHEN the migration is applied, then rolled back
        THEN the table and its primary key come back, and are gone again."""
        migration = _load_migration(ADRESSE_BDNB_MIGRATION_PATH)

        async with integration_engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text("DROP TABLE referentiel_adresse_bdnb"))
                assert await _relations(connection, "referentiel_adresse_bdnb") == []

                await connection.run_sync(_run_in_migration_context, migration.upgrade)

                assert await _relations(connection, "referentiel_adresse_bdnb") == [
                    "referentiel_adresse_bdnb"
                ]
                assert await _indexes(connection, "referentiel_adresse_bdnb") == {
                    "referentiel_adresse_bdnb_pkey": "btree",
                }

                await connection.run_sync(
                    _run_in_migration_context, migration.downgrade
                )

                assert await _relations(connection, "referentiel_adresse_bdnb") == []
            finally:
                await transaction.rollback()

        # the rollback left the real schema as the migration chain built it
        async with integration_engine.connect() as connection:
            assert await _relations(connection, "referentiel_adresse_bdnb") == [
                "referentiel_adresse_bdnb"
            ]
