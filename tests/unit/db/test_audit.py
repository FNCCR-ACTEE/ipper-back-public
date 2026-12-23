"""Unit tests for SQL audit parser functions (_extract_operation, _extract_table_name).

Tests cover sqlglot-based parsing of PostgreSQL statements including:
- Standard DML/DDL operations
- Schema-qualified table names
- CTEs (WITH clauses)
- Multi-line comments and docstring-style SQL headers
- PostgreSQL-specific syntax (UPDATE...FROM, UPSERT, RETURNING)
- PostGIS functions
- Edge cases (empty, malformed, excluded tables)
"""

from types import SimpleNamespace

import pytest

from app.db import audit as audit_module
from app.db.audit import (
    _drain_connection_buffer,
    _extract_operation,
    _extract_table_name,
    _session_connections,
    _sql_buffer,
    after_begin,
    after_transaction_end,
)


class TestExtractOperation:
    """Tests for _extract_operation()."""

    @pytest.mark.parametrize(
        "statement,expected",
        [
            ("INSERT INTO batiment (name) VALUES ('x')", "INSERT"),
            ("UPDATE batiment SET name = 'x'", "UPDATE"),
            ("DELETE FROM batiment WHERE id = 1", "DELETE"),
            ("CREATE TABLE batiment (id INT)", "CREATE"),
            ("DROP TABLE batiment", "DROP"),
            ("ALTER TABLE batiment ADD COLUMN name TEXT", "ALTER"),
            ("TRUNCATE TABLE batiment", "TRUNCATE"),
        ],
        ids=[
            "insert",
            "update",
            "delete",
            "create",
            "drop",
            "alter",
            "truncate",
        ],
    )
    def test_standard_operations(self, statement, expected):
        """GIVEN a standard SQL DML/DDL statement
        WHEN _extract_operation is called
        THEN the correct operation type is returned
        """
        assert _extract_operation(statement) == expected

    def test_select_not_captured(self):
        """GIVEN a SELECT statement
        WHEN _extract_operation is called
        THEN None is returned (SELECT is not an audited operation)
        """
        assert _extract_operation("SELECT * FROM batiment") is None

    def test_empty_string(self):
        """GIVEN an empty string
        WHEN _extract_operation is called
        THEN None is returned
        """
        assert _extract_operation("") is None

    def test_malformed_sql(self):
        """GIVEN a completely malformed SQL string
        WHEN _extract_operation is called
        THEN None is returned
        """
        assert _extract_operation("!!NOT SQL AT ALL!!") is None

    def test_with_multiline_comment(self):
        """GIVEN an INSERT preceded by a multi-line block comment
        WHEN _extract_operation is called
        THEN INSERT is correctly extracted
        """
        statement = """
        /* This is a multi-line comment
           spanning several lines
           about this batch insert */
        INSERT INTO batiment (name) VALUES ('test')
        """
        assert _extract_operation(statement) == "INSERT"

    def test_cte_with_delete(self):
        """GIVEN a CTE (WITH clause) followed by a DELETE
        WHEN _extract_operation is called
        THEN DELETE is returned (the actual DML operation, not the CTE)
        """
        statement = """
        WITH old_records AS (
            SELECT id FROM batiment WHERE age > 100
        )
        DELETE FROM site WHERE id IN (SELECT id FROM old_records)
        """
        assert _extract_operation(statement) == "DELETE"

    def test_cte_with_insert(self):
        """GIVEN a CTE (WITH clause) followed by an INSERT
        WHEN _extract_operation is called
        THEN INSERT is returned
        """
        statement = """
        WITH source_data AS (
            SELECT name, geom FROM staging_batiment
        )
        INSERT INTO batiment (name, geom) SELECT name, geom FROM source_data
        """
        assert _extract_operation(statement) == "INSERT"

    def test_cte_with_update(self):
        """GIVEN a CTE (WITH clause) followed by an UPDATE
        WHEN _extract_operation is called
        THEN UPDATE is returned
        """
        statement = """
        WITH new_labels AS (
            SELECT id, UPPER(name) AS label FROM batiment
        )
        UPDATE batiment SET label = nl.label FROM new_labels nl WHERE batiment.id = nl.id
        """
        assert _extract_operation(statement) == "UPDATE"


class TestExtractTableName:
    """Tests for _extract_table_name()."""

    # --- Standard DML ---

    def test_insert_simple(self):
        """GIVEN a simple INSERT INTO statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert (
            _extract_table_name("INSERT INTO batiment (name) VALUES ('x')")
            == "batiment"
        )

    def test_update_simple(self):
        """GIVEN a simple UPDATE statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert _extract_table_name("UPDATE batiment SET name = 'x'") == "batiment"

    def test_delete_simple(self):
        """GIVEN a simple DELETE FROM statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert _extract_table_name("DELETE FROM batiment WHERE id = 1") == "batiment"

    # --- DDL ---

    def test_create_table(self):
        """GIVEN a CREATE TABLE statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert (
            _extract_table_name(
                "CREATE TABLE batiment (id SERIAL PRIMARY KEY, name TEXT)"
            )
            == "batiment"
        )

    def test_drop_table(self):
        """GIVEN a DROP TABLE statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert _extract_table_name("DROP TABLE batiment") == "batiment"

    def test_alter_table(self):
        """GIVEN an ALTER TABLE statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert (
            _extract_table_name("ALTER TABLE batiment ADD COLUMN label TEXT")
            == "batiment"
        )

    def test_truncate_table(self):
        """GIVEN a TRUNCATE TABLE statement
        WHEN _extract_table_name is called
        THEN the target table name is returned
        """
        assert _extract_table_name("TRUNCATE TABLE batiment") == "batiment"

    # --- Schema-qualified names ---

    def test_schema_qualified_insert(self):
        """GIVEN an INSERT with schema-qualified table (public.batiment)
        WHEN _extract_table_name is called
        THEN only the table name is returned, not the schema
        """
        assert (
            _extract_table_name("INSERT INTO public.batiment (name) VALUES ('x')")
            == "batiment"
        )

    def test_schema_qualified_update(self):
        """GIVEN an UPDATE with schema-qualified table
        WHEN _extract_table_name is called
        THEN only the table name is returned
        """
        assert (
            _extract_table_name("UPDATE public.batiment SET name = 'x'") == "batiment"
        )

    # --- Quoted identifiers ---

    def test_quoted_table_name(self):
        """GIVEN a DELETE with double-quoted table name
        WHEN _extract_table_name is called
        THEN the table name is returned without quotes
        """
        assert _extract_table_name('DELETE FROM "batiment" WHERE id = 1') == "batiment"

    def test_quoted_schema_qualified(self):
        """GIVEN an INSERT with quoted schema-qualified table
        WHEN _extract_table_name is called
        THEN the table name is returned lowercase
        """
        assert (
            _extract_table_name('INSERT INTO public."Batiment" (name) VALUES (1)')
            == "batiment"
        )

    # --- PostgreSQL-specific syntax ---

    def test_update_from(self):
        """GIVEN a PostgreSQL UPDATE...FROM statement with join
        WHEN _extract_table_name is called
        THEN the primary target table is returned (not the FROM table)
        """
        statement = """
        UPDATE batiment SET label = s.label
        FROM site s
        WHERE batiment.site_id = s.id
        """
        assert _extract_table_name(statement) == "batiment"

    def test_insert_on_conflict(self):
        """GIVEN a PostgreSQL INSERT...ON CONFLICT DO UPDATE (UPSERT)
        WHEN _extract_table_name is called
        THEN the target table is returned
        """
        statement = """
        INSERT INTO batiment (id, name) VALUES (1, 'x')
        ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name
        """
        assert _extract_table_name(statement) == "batiment"

    def test_insert_returning(self):
        """GIVEN a PostgreSQL INSERT...RETURNING statement
        WHEN _extract_table_name is called
        THEN the target table is returned
        """
        assert (
            _extract_table_name("INSERT INTO batiment (name) VALUES ('x') RETURNING id")
            == "batiment"
        )

    def test_delete_using(self):
        """GIVEN a PostgreSQL DELETE...USING statement
        WHEN _extract_table_name is called
        THEN the primary target table is returned (not the USING table)
        """
        statement = """
        DELETE FROM batiment
        USING site
        WHERE batiment.site_id = site.id
        """
        assert _extract_table_name(statement) == "batiment"

    # --- CTEs (WITH clauses) ---

    def test_cte_with_delete(self):
        """GIVEN a CTE followed by a DELETE
        WHEN _extract_table_name is called
        THEN the DELETE target table is returned (not the CTE source table)
        """
        statement = """
        WITH old_records AS (
            SELECT id FROM staging_data WHERE created_at < '2020-01-01'
        )
        DELETE FROM batiment WHERE id IN (SELECT id FROM old_records)
        """
        assert _extract_table_name(statement) == "batiment"

    def test_cte_with_insert(self):
        """GIVEN a CTE followed by an INSERT...SELECT
        WHEN _extract_table_name is called
        THEN the INSERT target table is returned (not the CTE source)
        """
        statement = """
        WITH source AS (
            SELECT name, geom FROM staging_batiment WHERE valid = true
        )
        INSERT INTO batiment (name, geom) SELECT name, geom FROM source
        """
        assert _extract_table_name(statement) == "batiment"

    def test_cte_with_update(self):
        """GIVEN a CTE followed by an UPDATE...FROM
        WHEN _extract_table_name is called
        THEN the UPDATE target table is returned
        """
        statement = """
        WITH computed AS (
            SELECT id, UPPER(name) AS upper_name FROM batiment
        )
        UPDATE batiment SET name = c.upper_name FROM computed c WHERE batiment.id = c.id
        """
        assert _extract_table_name(statement) == "batiment"

    def test_multiple_ctes(self):
        """GIVEN multiple CTEs followed by a DELETE
        WHEN _extract_table_name is called
        THEN the DELETE target table is returned
        """
        statement = """
        WITH
            stale AS (SELECT id FROM batiment WHERE updated_at < '2020-01-01'),
            orphan AS (SELECT id FROM batiment WHERE site_id IS NULL)
        DELETE FROM batiment WHERE id IN (SELECT id FROM stale UNION SELECT id FROM orphan)
        """
        assert _extract_table_name(statement) == "batiment"

    # --- Multi-line comments and docstring-style headers ---

    def test_multiline_block_comment(self):
        """GIVEN an INSERT preceded by a multi-line /* */ block comment
        WHEN _extract_table_name is called
        THEN the table is correctly extracted
        """
        statement = """
        /* Batch import of new buildings
           from the annual census data.
           Processed by ETL pipeline. */
        INSERT INTO batiment (name, census_year) VALUES ('Mairie', 2025)
        """
        assert _extract_table_name(statement) == "batiment"

    def test_inline_comments_between_clauses(self):
        """GIVEN a DELETE with inline -- comments between clauses
        WHEN _extract_table_name is called
        THEN the table is correctly extracted
        """
        statement = """
        DELETE FROM batiment -- target table for cleanup
        WHERE updated_at < NOW() - INTERVAL '2 years' -- retention policy
        """
        assert _extract_table_name(statement) == "batiment"

    # --- PostGIS ---

    def test_postgis_update_with_st_functions(self):
        """GIVEN an UPDATE using PostGIS ST_ functions
        WHEN _extract_table_name is called
        THEN the target table is returned (not confused by function args)
        """
        statement = """
        UPDATE batiment SET geom = ST_SetSRID(ST_MakePoint(2.35, 48.85), 4326)
        WHERE id = 1
        """
        assert _extract_table_name(statement) == "batiment"

    # --- Excluded tables ---

    def test_excluded_audit_sql_log(self):
        """GIVEN an INSERT into the audit_sql_log table (excluded)
        WHEN _extract_table_name is called
        THEN None is returned
        """
        assert (
            _extract_table_name("INSERT INTO audit_sql_log (operation) VALUES ('test')")
            is None
        )

    def test_excluded_alembic_version(self):
        """GIVEN an UPDATE on alembic_version (excluded)
        WHEN _extract_table_name is called
        THEN None is returned
        """
        assert (
            _extract_table_name("UPDATE alembic_version SET version_num = 'abc'")
            is None
        )

    def test_excluded_mcp_oauth_kv(self):
        """GIVEN an upsert into mcp_oauth_kv (excluded: its keys are OAuth secrets)
        WHEN _extract_table_name is called
        THEN None is returned
        """
        statement = """
        INSERT INTO mcp_oauth_kv (collection, key, value, expires_at)
        VALUES ('mcp-authorization-codes', 'code', '{}', NULL)
        ON CONFLICT (collection, key) DO UPDATE SET value = EXCLUDED.value
        """
        assert _extract_table_name(statement) is None

    @pytest.mark.parametrize(
        "statement",
        [
            "INSERT INTO referentiel_adresse (cle_interop_ban) VALUES ('x')",
            "INSERT INTO referentiel_adresse_bdnb (cle_interop_ban) VALUES ('x')",
            "UPDATE referentiel_rnb SET hauteur = 12",
            "DELETE FROM referentiel_parcelle WHERE reference_cadastrale = 'x'",
        ],
        ids=["adresse", "adresse_bdnb", "rnb", "parcelle"],
    )
    def test_excluded_referentiel_tables(self, statement):
        """GIVEN a DML on a geographic reference table (excluded)
        WHEN _extract_table_name is called
        THEN None is returned
        """
        assert _extract_table_name(statement) is None

    # --- Edge cases ---

    def test_empty_string(self):
        """GIVEN an empty string
        WHEN _extract_table_name is called
        THEN None is returned
        """
        assert _extract_table_name("") is None

    def test_create_table_if_not_exists(self):
        """GIVEN a CREATE TABLE IF NOT EXISTS statement
        WHEN _extract_table_name is called
        THEN the table name is returned
        """
        assert (
            _extract_table_name("CREATE TABLE IF NOT EXISTS batiment (id SERIAL)")
            == "batiment"
        )

    def test_drop_table_if_exists(self):
        """GIVEN a DROP TABLE IF EXISTS statement
        WHEN _extract_table_name is called
        THEN the table name is returned
        """
        assert _extract_table_name("DROP TABLE IF EXISTS batiment") == "batiment"

    def test_table_name_lowercase(self):
        """GIVEN a statement with uppercase table name
        WHEN _extract_table_name is called
        THEN the table name is returned in lowercase
        """
        assert _extract_table_name("UPDATE BATIMENT SET x = 1") == "batiment"


class TestSessionConnectionBuffer:
    """Logs buffered on a connection follow the session that owns it."""

    @pytest.fixture(autouse=True)
    def audit_enabled(self, monkeypatch):
        monkeypatch.setattr(
            audit_module,
            "get_audit_settings",
            lambda: SimpleNamespace(sql_http_logs=True),
        )
        _sql_buffer.set({})
        _session_connections.set({})

    def test_drain_takes_the_logs_of_the_session_connection(self):
        """GIVEN a session that began a transaction on a connection holding
        buffered logs (Core DML, never flushed)
        WHEN the connection buffer is drained for that session
        THEN the logs are returned once and the buffer is empty
        """
        session, connection = object(), object()
        after_begin(session, transaction=None, connection=connection)
        _sql_buffer.set({id(connection): ["log-1", "log-2"]})

        assert _drain_connection_buffer(session) == ["log-1", "log-2"]
        assert _drain_connection_buffer(session) == []
        assert _sql_buffer.get() == {}

    def test_unknown_session_drains_nothing(self):
        """GIVEN a session that never began a transaction
        WHEN its connection buffer is drained
        THEN nothing comes back and other buffers are untouched
        """
        _sql_buffer.set({42: ["log"]})

        assert _drain_connection_buffer(object()) == []
        assert _sql_buffer.get() == {42: ["log"]}

    def test_root_transaction_end_forgets_the_session(self):
        """GIVEN a session whose root transaction ends without commit nor
        rollback (closed), with logs still on its connection
        WHEN the transaction ends
        THEN the mapping and the leftover logs are dropped
        """
        session, connection = object(), object()
        after_begin(session, transaction=None, connection=connection)
        _sql_buffer.set({id(connection): ["stale"]})

        after_transaction_end(session, SimpleNamespace(parent=None))

        assert _session_connections.get() == {}
        assert _sql_buffer.get() == {}

    def test_savepoint_end_keeps_the_session(self):
        """GIVEN a session with a savepoint
        WHEN only the savepoint ends
        THEN the mapping stays for the root transaction's commit
        """
        session, connection = object(), object()
        after_begin(session, transaction=None, connection=connection)

        after_transaction_end(session, SimpleNamespace(parent=object()))

        assert _session_connections.get() == {id(session): id(connection)}
