"""Helpers to assert on the SQL actually executed by a request.

Useful when a query parameter is meant to change *how much data* is read, not
only how it is serialized: recording the statements proves the heavy column was
deferred at the DB layer instead of being fetched and then hidden from the JSON.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine


@contextmanager
def record_sql_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """Record every SQL statement executed on the engine's connections."""
    executed: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        executed.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield executed
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _record)


def is_write_statement(statement: str) -> bool:
    """True for DML statements (INSERT/UPDATE/DELETE), which take write locks."""
    return statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))


def selects_column(statements: list[str], column: str) -> bool:
    """True when one of the recorded SELECTs reads ``column``.

    Pass the qualified name (``site.emprise``) to target a specific table: a
    single request often loads several tables sharing a column name.
    """
    return any(
        statement.lstrip().upper().startswith("SELECT") and column in statement
        for statement in statements
    )
