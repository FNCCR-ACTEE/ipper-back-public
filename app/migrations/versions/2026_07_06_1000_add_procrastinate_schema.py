"""add_procrastinate_schema

Apply the Procrastinate task-queue schema (tables, types, functions, triggers)
shipped with the installed procrastinate package, so the standard
``make migrate-db`` bootstraps the queue alongside the application tables.

The schema SQL is executed through the raw driver connection (no parameters),
so the ``%`` characters inside the PL/pgSQL function bodies are sent verbatim
to PostgreSQL instead of being treated as psycopg placeholders.

Revision ID: 2026_07_06_1000
Revises: 2026_06_29_1640
Create Date: 2026-07-06 10:00:00.000000+02:00

"""

from collections.abc import Sequence
from importlib import resources

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_07_06_1000"
down_revision: str | None = "2026_06_29_1640"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    schema_sql = (resources.files("procrastinate.sql") / "schema.sql").read_text(
        encoding="utf-8"
    )
    # psycopg reads "%" as a parameter placeholder, but the PL/pgSQL RAISE
    # statements in the schema contain literal "%". Double them so psycopg
    # restores a single literal "%" (this mirrors procrastinate's own
    # SchemaManager.apply_schema behaviour).
    op.get_bind().exec_driver_sql(schema_sql.replace("%", "%%"))


def downgrade() -> None:
    # Drop every procrastinate_* object dynamically (functions, tables and
    # types), since their exact names/signatures vary across procrastinate
    # versions.
    op.execute(
        """
        DO $$
        DECLARE
            r record;
        BEGIN
            FOR r IN
                SELECT oid::regprocedure::text AS signature
                FROM pg_proc
                WHERE proname LIKE 'procrastinate_%'
            LOOP
                EXECUTE 'DROP FUNCTION IF EXISTS ' || r.signature || ' CASCADE';
            END LOOP;
            FOR r IN
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = current_schema()
                  AND tablename LIKE 'procrastinate_%'
            LOOP
                EXECUTE 'DROP TABLE IF EXISTS ' || quote_ident(r.tablename)
                    || ' CASCADE';
            END LOOP;
            FOR r IN
                SELECT typname FROM pg_type WHERE typname LIKE 'procrastinate_%'
            LOOP
                EXECUTE 'DROP TYPE IF EXISTS ' || quote_ident(r.typname)
                    || ' CASCADE';
            END LOOP;
        END $$;
        """
    )
