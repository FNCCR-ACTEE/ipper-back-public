"""Shadow-schema loading of the ``referentiel_*`` tables.

Two loads rebuild a whole table rather than patching it: the BDNB address
source (``referentiel_adresse_bdnb``) and the State-0 bootstrap of
``referentiel_adresse``. Both follow the same four steps:

1. own a work schema (``check_work_schema``) and give it an empty copy of the
   table, made with ``CREATE TABLE … (LIKE public.… INCLUDING DEFAULTS)`` —
   the NOT NULL constraints come along, the indexes and the comments do not;
2. stream the rows in with ``COPY … FROM STDIN``;
3. build the canonical indexes and put the comments the model declares back on
   the columns — the model is the reference ``alembic check`` compares, and the
   copy carried none of them;
4. swap the shadow table into ``public`` in one short transaction, with a lock
   timeout: a session holding a lock on the table must make the swap give up
   (leaving the shadow schema in place) rather than queue every reader behind
   it; the caller then drops the work schema.

Nothing is written to ``public`` before the swap, so a failure anywhere above
leaves the current dataset in place.

The load runs as the role that owns ``public.referentiel_*``: it needs
``CREATE`` on the database for its work schema, and the ownership that lets it
drop and replace the table it loads. Ownership and privileges are not rebuilt —
``CREATE TABLE … (LIKE …)`` copies neither of them — so the swapped table
carries the privileges of the loading role, as in ``referentiel_sample``. A
role that was granted ``SELECT`` on the previous table has to be granted it
again on the new one.
"""

from collections.abc import Iterable, Sequence
import logging

from psycopg import Connection, sql
from sqlalchemy import Table

from app.services.referentiel_sample import check_work_schema


logger = logging.getLogger(__name__)


def create_shadow_table(
    conn: Connection, *, schema: str, shadow_table: str, like_table: str
) -> None:
    """Own the work schema and give it an empty copy of ``like_table``."""
    check_work_schema(schema)
    conn.execute(
        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
    )
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    conn.execute(
        sql.SQL("CREATE TABLE {}.{} (LIKE public.{} INCLUDING DEFAULTS)").format(
            sql.Identifier(schema),
            sql.Identifier(shadow_table),
            sql.Identifier(like_table),
        )
    )
    conn.commit()


def drop_work_schema(conn: Connection, *, schema: str) -> None:
    """Drop the work schema and whatever a load left in it.

    A failure after the copy leaves gigabytes of staged rows behind that no run
    reads again; the next one starts by dropping the schema anyway, and an
    environment with a small disk should not have to wait for it.
    """
    check_work_schema(schema)
    conn.rollback()
    conn.execute(
        sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
    )
    conn.commit()


def copy_rows(
    conn: Connection,
    *,
    schema: str,
    table: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[object]],
) -> None:
    """Stream ``rows`` into the shadow table, one ``COPY`` per call.

    The column list is explicit: the shadow table is a copy, and a column added
    to the target later must not shift the values of a load that predates it.
    """
    statement = sql.SQL("COPY {}.{} ({}) FROM STDIN").format(
        sql.Identifier(schema),
        sql.Identifier(table),
        sql.SQL(", ").join(sql.Identifier(name) for name in columns),
    )
    with conn.cursor() as cursor:
        with cursor.copy(statement) as copy:
            for row in rows:
                copy.write_row(row)


def build_primary_key(
    conn: Connection, *, schema: str, shadow_table: str, name: str, column: str
) -> None:
    """Build the canonical primary key on the shadow table.

    Nothing reads the shadow table, so no ``CONCURRENTLY``; the memory ceiling
    keeps the unique index build out of temporary sorts.
    """
    conn.execute("SET maintenance_work_mem = '512MB'")
    conn.execute(
        sql.SQL("CREATE UNIQUE INDEX {} ON {}.{} ({})").format(
            sql.Identifier(name),
            sql.Identifier(schema),
            sql.Identifier(shadow_table),
            sql.Identifier(column),
        )
    )
    conn.execute(
        sql.SQL(
            "ALTER TABLE {}.{} ADD CONSTRAINT {} PRIMARY KEY USING INDEX {}"
        ).format(
            sql.Identifier(schema),
            sql.Identifier(shadow_table),
            sql.Identifier(name),
            sql.Identifier(name),
        )
    )
    conn.commit()


def build_gist_index(
    conn: Connection, *, schema: str, shadow_table: str, name: str, column: str
) -> None:
    """Build the canonical GiST index of a geometry column on the shadow table."""
    conn.execute(
        sql.SQL("CREATE INDEX {} ON {}.{} USING gist ({})").format(
            sql.Identifier(name),
            sql.Identifier(schema),
            sql.Identifier(shadow_table),
            sql.Identifier(column),
        )
    )
    conn.commit()


def apply_comments(
    conn: Connection, *, schema: str, shadow_table: str, model_table: Table
) -> None:
    """Put the comments the model declares on the shadow table.

    ``CREATE TABLE (LIKE …)`` copies none of them, and ``alembic check``
    compares the comments of the database with the model's.
    """
    conn.execute(
        sql.SQL("COMMENT ON TABLE {}.{} IS {}").format(
            sql.Identifier(schema),
            sql.Identifier(shadow_table),
            sql.Literal(model_table.comment),
        )
    )
    for column in model_table.columns:
        conn.execute(
            sql.SQL("COMMENT ON COLUMN {}.{}.{} IS {}").format(
                sql.Identifier(schema),
                sql.Identifier(shadow_table),
                sql.Identifier(column.name),
                sql.Literal(column.comment),
            )
        )
    conn.commit()


def swap_shadow_table(
    conn: Connection, *, schema: str, shadow_table: str, table: str
) -> None:
    """Drop the current table and move the shadow one into ``public``.

    One short transaction, with a lock timeout: readers block for milliseconds,
    and a table locked elsewhere makes the swap give up rather than wait.
    """
    logger.info("Swapping %s.%s into public.%s", schema, shadow_table, table)
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute(
            sql.SQL("DROP TABLE IF EXISTS public.{}").format(sql.Identifier(table))
        )
        conn.execute(
            sql.SQL("ALTER TABLE {}.{} RENAME TO {}").format(
                sql.Identifier(schema),
                sql.Identifier(shadow_table),
                sql.Identifier(table),
            )
        )
        conn.execute(
            sql.SQL("ALTER TABLE {}.{} SET SCHEMA public").format(
                sql.Identifier(schema), sql.Identifier(table)
            )
        )
        conn.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))


def analyze_table(conn: Connection, *, table: str) -> None:
    """Give the planner the statistics of the freshly swapped table."""
    conn.execute(sql.SQL("ANALYZE public.{}").format(sql.Identifier(table)))
    conn.commit()
