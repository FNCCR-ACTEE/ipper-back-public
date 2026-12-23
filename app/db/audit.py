"""SQL Audit Tracking service with buffer-after-commit pattern.

Automatically captures all SQL queries via SQLAlchemy engine events.
Uses a buffer pattern to ensure audit logs only persist on successful transactions.
Works with AsyncSession for async SQLAlchemy operations.

Statements are buffered per connection (``after_cursor_execute``), then handed to
the session that owns the connection: by ``after_flush`` for ORM writes, and at
commit for Core DML run through ``session.execute`` (``insert()``, ``delete()``,
``text()``), which flushes nothing. ``after_begin`` records which connection a
session uses so that commit and rollback can drain its buffer without touching
the connection; ``after_transaction_end`` forgets it.
"""

from contextvars import ContextVar
import logging
import time
from typing import Any
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp, parse_one
from sqlglot.errors import ParseError

from app.core.context import request_id_ctx, user_id_ctx
from app.core.settings import get_audit_settings
from app.models.audit.sql import AuditSqlLog


logger = logging.getLogger(__name__)


# Buffer to store SQL logs before commit
# Key: Connection object ID, Value: List of AuditSqlLog entries
_sql_buffer: ContextVar[dict[int, list[AuditSqlLog]]] = ContextVar(
    "sql_buffer", default={}
)

# Map session objects to buffered logs for after_commit lookup
# Key: Session object ID, Value: List of AuditSqlLog entries
_session_buffer: ContextVar[dict[int, list[AuditSqlLog]]] = ContextVar(
    "session_buffer", default={}
)

# Query execution start time tracking
# Key: (connection_id, statement), Value: start_time
_query_start_times: ContextVar[dict[tuple[int, str], float]] = ContextVar(
    "query_start_times", default={}
)

# Connection used by each session's transaction, recorded at after_begin
# Key: Session object ID, Value: Connection object ID
_session_connections: ContextVar[dict[int, int]] = ContextVar(
    "session_connections", default={}
)

# Tables to exclude from audit logging
EXCLUDED_TABLES = {
    "audit_sql_log",  # Don't audit the audit table itself
    "audit_http_log",  # Don't audit HTTP logs
    "audit_activity",  # Don't audit activity logs
    "audit_mcp_call",  # Don't audit the MCP call journal
    "alembic_version",  # Don't audit migrations
    "sessions",  # Don't audit session data (sensitive)
    "data_diff",  # Queue bookkeeping: the diff rows are their own audit trail
    # Geographic reference datasets: copies of national data owned by the data
    # team. Their changes arrive through the data_diff queue, which is their own
    # trail, and their volume makes a per-row SQL audit log noise.
    "referentiel_adresse",
    "referentiel_adresse_bdnb",
    "referentiel_parcelle",
    "referentiel_rnb",
    # State of the MCP OAuth proxy: the keys are authorization codes, transaction
    # ids and token ids in clear. user_mcp_authorization and audit_mcp_call are
    # the trail of what the assistants do.
    "mcp_oauth_kv",
}

# Operations to capture (mapped from sqlglot AST key -> audit operation name)
# sqlglot uses specific keys like "truncatetable" and "alter" instead of raw SQL keywords
_SQLGLOT_KEY_TO_OPERATION: dict[str, str] = {
    "insert": "INSERT",
    "update": "UPDATE",
    "delete": "DELETE",
    "alter": "ALTER",
    "create": "CREATE",
    "drop": "DROP",
    "truncatetable": "TRUNCATE",
}

CAPTURED_OPERATIONS = set(_SQLGLOT_KEY_TO_OPERATION.values())


def _parse_statement(statement: str) -> exp.Expression | None:
    """Parse SQL statement into sqlglot AST.

    Args:
        statement: SQL query text

    Returns:
        Parsed AST or None on parse failure
    """
    try:
        return parse_one(statement, dialect="postgres")
    except ParseError:
        return None


def _extract_operation(statement: str) -> str | None:
    """Extract SQL operation from statement using sqlglot AST parsing.

    Args:
        statement: SQL query text

    Returns:
        Operation type (INSERT, UPDATE, etc.) or None if not a captured operation
    """
    tree = _parse_statement(statement)
    if tree is None:
        return None
    return _SQLGLOT_KEY_TO_OPERATION.get(tree.key)


def _extract_table_name(statement: str) -> str | None:
    """Extract primary target table name from SQL statement using sqlglot AST.

    sqlglot's tree.find(exp.Table) traverses depth-first and always returns
    the primary target table first (INSERT INTO target, UPDATE target, etc.),
    even in complex cases like UPDATE...FROM, CTEs, or subqueries.

    Handles schema-qualified names (public.batiment -> batiment),
    quoted identifiers, CTEs, and PostgreSQL-specific syntax.

    Args:
        statement: SQL query text

    Returns:
        Table name or None if excluded table or unparseable
    """
    tree = _parse_statement(statement)
    if tree is None:
        return None

    try:
        tbl = tree.find(exp.Table)
        if tbl is None:
            return None
        table_name = tbl.name.lower()
        return None if table_name in EXCLUDED_TABLES else table_name
    except Exception:
        return None


def _sanitize_parameters(params: dict[str, Any] | tuple | None) -> dict | None:
    """Sanitize SQL parameters for JSON storage.

    Args:
        params: Query parameters from SQLAlchemy

    Returns:
        JSON-safe dictionary or None
    """
    if not params:
        return None

    try:
        # Convert tuple to dict with positional keys
        if isinstance(params, (tuple, list)):
            params = {f"${i}": val for i, val in enumerate(params, 1)}

        # Sanitize values
        sanitized = {}
        for key, value in params.items():
            if isinstance(value, UUID):
                sanitized[key] = str(value)
            elif isinstance(value, (str, int, float, bool, type(None))):
                sanitized[key] = value
            else:
                # Skip complex objects
                sanitized[key] = f"<{type(value).__name__}>"

        return sanitized
    except Exception as e:
        logger.warning(f"[AUDIT SQL] Failed to sanitize parameters: {e}")
        return None


def _extract_connection_info(conn: Connection) -> str | None:
    """Extract connection information from SQLAlchemy Connection.

    Args:
        conn: Database connection

    Returns:
        JSON string with connection details (host, port, database, driver) or None

    Example:
        >>> info = _extract_connection_info(conn)
        >>> print(info)
        '{"host": "localhost", "port": 5432, "database": "gis", "driver": "postgresql+asyncpg"}'
    """
    import json

    try:
        url = conn.engine.url
        info = {
            "host": url.host,
            "port": url.port,
            "database": url.database,
            "driver": url.drivername,
        }
        return json.dumps(info)
    except Exception as e:
        logger.warning(f"[AUDIT SQL] Failed to extract connection info: {e}")
        return None


@event.listens_for(Engine, "before_cursor_execute", retval=True)
def before_cursor_execute(
    conn: Connection,
    cursor: Any,
    statement: str,
    parameters: dict[str, Any] | tuple,
    context: Any,
    executemany: bool,
) -> tuple[str, dict[str, Any] | tuple]:
    """Capture query start time before execution.

    SQLAlchemy event listener that runs before each SQL query.

    Args:
        conn: Database connection
        cursor: DB-API cursor
        statement: SQL query text
        parameters: Query parameters
        context: Execution context
        executemany: Whether this is an executemany() call

    Returns:
        Tuple of (statement, parameters) unchanged
    """
    # Skip if SQL audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return statement, parameters

    # Extract operation
    operation = _extract_operation(statement)
    if not operation:
        return statement, parameters

    logger.debug(
        f"[AUDIT SQL] before_cursor_execute: operation={operation}, statement={statement[:100]}"
    )

    # Store start time
    conn_id = id(conn)
    start_times = _query_start_times.get({})
    start_times[(conn_id, statement)] = time.perf_counter()
    _query_start_times.set(start_times)

    return statement, parameters


@event.listens_for(Engine, "after_cursor_execute")
def after_cursor_execute(
    conn: Connection,
    cursor: Any,
    statement: str,
    parameters: dict[str, Any] | tuple,
    context: Any,
    executemany: bool,
) -> None:
    """Capture SQL query and add to buffer after execution.

    SQLAlchemy event listener that runs after each SQL query.
    Logs are buffered and only persisted on transaction commit.

    Args:
        conn: Database connection
        cursor: DB-API cursor
        statement: SQL query text
        parameters: Query parameters
        context: Execution context
        executemany: Whether this is an executemany() call
    """
    # Skip if SQL audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    try:
        # Extract operation
        operation = _extract_operation(statement)
        if not operation:
            return

        # Calculate duration
        conn_id = id(conn)
        start_times = _query_start_times.get({})
        start_time = start_times.pop((conn_id, statement), None)
        _query_start_times.set(start_times)

        if start_time is None:
            # Fallback if start_time not found
            duration_ms = 0.0
        else:
            duration_ms = (time.perf_counter() - start_time) * 1000

        # Extract table name
        table_name = _extract_table_name(statement)
        if table_name is None:
            # Skip if excluded table or unparseable
            logger.debug(
                f"[AUDIT SQL] Skipping query (excluded or unparseable table): {statement[:100]}"
            )
            return

        logger.debug(
            f"[AUDIT SQL] after_cursor_execute: operation={operation}, table={table_name}, duration={duration_ms:.2f}ms"
        )

        # Get context from ContextVars
        request_id = request_id_ctx.get()
        user_id = user_id_ctx.get()

        # Sanitize parameters
        sanitized_params = _sanitize_parameters(parameters)

        # Extract connection info
        connection_info = _extract_connection_info(conn)

        # Create audit log entry
        audit_log = AuditSqlLog(
            request_id=request_id,
            user_id=user_id,
            operation=operation,
            table_name=table_name,
            statement=statement,
            parameters=sanitized_params,
            rows_affected=cursor.rowcount if cursor.rowcount >= 0 else None,
            duration_ms=round(duration_ms, 2),
            connection_info=connection_info,
        )

        # Add to buffer
        buffer = _sql_buffer.get({})
        if conn_id not in buffer:
            buffer[conn_id] = []
        buffer[conn_id].append(audit_log)
        _sql_buffer.set(buffer)

        logger.debug(
            f"[AUDIT SQL] Buffered audit log for conn_id={conn_id}, buffer size={len(buffer[conn_id])}"
        )

    except Exception as e:
        logger.error(f"[AUDIT SQL] Failed to capture query: {e}", exc_info=True)


@event.listens_for(AsyncSession.sync_session_class, "after_begin")
def after_begin(session, transaction, connection: Connection) -> None:
    """Remember which connection the session writes through.

    Core DML run with ``session.execute`` never flushes, so its buffered logs
    stay on the connection: commit and rollback need this mapping to find them.

    Args:
        session: Internal sync session
        transaction: Session transaction being begun (root or savepoint)
        connection: Connection bound to that transaction
    """
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    mapping = _session_connections.get({})
    mapping[id(session)] = id(connection)
    _session_connections.set(mapping)


def _drain_connection_buffer(session) -> list[AuditSqlLog]:
    """Take the logs still buffered on the session's connection (Core DML)."""
    conn_id = _session_connections.get({}).get(id(session))
    if conn_id is None:
        return []
    conn_buffer = _sql_buffer.get({})
    logs = conn_buffer.pop(conn_id, [])
    _sql_buffer.set(conn_buffer)
    return logs


@event.listens_for(AsyncSession.sync_session_class, "after_transaction_end")
def after_transaction_end(session, transaction) -> None:
    """Forget the session's connection once its root transaction is over.

    Whatever is still buffered on that connection at this point belongs to a
    transaction that was neither committed nor rolled back (session closed):
    it is dropped rather than left for a later session on the same connection.

    Args:
        session: Internal sync session
        transaction: Session transaction that ended
    """
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    if transaction.parent is not None:
        return

    try:
        _drain_connection_buffer(session)
        mapping = _session_connections.get({})
        mapping.pop(id(session), None)
        _session_connections.set(mapping)
    except Exception as e:
        logger.warning(f"[AUDIT SQL] Failed to clear session mapping: {e}")


@event.listens_for(AsyncSession.sync_session_class, "after_flush")
def after_flush(session, flush_context) -> None:
    """Transfer buffered SQL logs from connection buffer to session buffer after flush.

    This runs after flush but before commit, when we still have access to the session's connection.
    We transfer logs from the connection-based buffer to a session-based buffer.

    Args:
        session: Session object (still active, not yet committed)
        flush_context: Flush context
    """
    # Skip if SQL audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    try:
        logger.debug("[AUDIT SQL] after_flush event triggered")

        # Get the connection ID while the session is still active
        conn_id = id(session.connection())
        session_id = id(session)

        # Move logs from connection buffer to session buffer
        conn_buffer = _sql_buffer.get({})
        logs = conn_buffer.pop(conn_id, [])
        _sql_buffer.set(conn_buffer)

        if logs:
            sess_buffer = _session_buffer.get({})
            if session_id not in sess_buffer:
                sess_buffer[session_id] = []
            sess_buffer[session_id].extend(logs)
            _session_buffer.set(sess_buffer)
            logger.debug(
                f"[AUDIT SQL] Moved {len(logs)} logs from conn_id={conn_id} to session_id={session_id}"
            )

    except Exception as e:
        logger.error(f"[AUDIT SQL] Failed in after_flush handler: {e}", exc_info=True)


@event.listens_for(AsyncSession.sync_session_class, "after_commit")
def after_commit(session) -> None:
    """Persist buffered SQL logs after successful transaction commit.

    SQLAlchemy event listener that runs after each transaction commit.
    Writes all buffered audit logs to the database.

    Note: This runs on the sync session class used internally by AsyncSession.
    We create a new session to persist audit logs, as the original session is
    already in 'committed' state and can't be reused.

    Args:
        session: Internal sync session (already committed)
    """
    # Skip if SQL audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    try:
        logger.debug("[AUDIT SQL] after_commit event triggered")

        # Logs moved by the flushes, plus those of Core DML still on the connection
        session_id = id(session)
        sess_buffer = _session_buffer.get({})
        logs = sess_buffer.pop(session_id, []) + _drain_connection_buffer(session)
        _session_buffer.set(sess_buffer)

        if not logs:
            logger.debug(f"[AUDIT SQL] No logs to persist for session_id={session_id}")
            return

        logger.info(
            f"[AUDIT SQL] Persisting {len(logs)} audit logs for session_id={session_id}"
        )

        # Get the engine from the session and create a NEW session for audit persistence
        # We can't reuse the session passed to this function (it's already committed)
        from app.db.database import db

        if db.session_factory is None:
            logger.error("[AUDIT SQL] Cannot persist: session_factory not initialized")
            return

        # Create a new sync session from the async session factory
        # We need to use the sync engine directly
        from sqlalchemy.orm import sessionmaker

        sync_session_factory = sessionmaker(bind=session.bind)
        new_session = sync_session_factory()

        try:
            # Persist audit logs using bulk insert in the new session
            new_session.bulk_save_objects(logs)
            new_session.commit()
            logger.info(f"[AUDIT SQL] Successfully persisted {len(logs)} audit logs")
        except Exception as persist_error:
            logger.error(
                f"[AUDIT SQL] Failed to persist: {persist_error}", exc_info=True
            )
            new_session.rollback()
        finally:
            new_session.close()

    except Exception as e:
        logger.error(f"[AUDIT SQL] Failed in after_commit handler: {e}", exc_info=True)


@event.listens_for(AsyncSession.sync_session_class, "after_rollback")
def after_rollback(session) -> None:
    """Clear buffered SQL logs after transaction rollback.

    SQLAlchemy event listener that runs after each transaction rollback.
    Discards all buffered audit logs without persisting them.

    Note: This runs on the sync session class used internally by AsyncSession.

    Args:
        session: Internal sync session
    """
    # Skip if SQL audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.sql_http_logs:
        return

    try:
        # Clear the session buffer and what Core DML left on the connection
        session_id = id(session)
        sess_buffer = _session_buffer.get({})
        discarded = len(sess_buffer.pop(session_id, []))
        _session_buffer.set(sess_buffer)
        discarded += len(_drain_connection_buffer(session))

        if discarded > 0:
            logger.debug(f"[AUDIT SQL] Discarded {discarded} audit logs after rollback")

    except Exception as e:
        logger.warning(f"[AUDIT SQL] Failed to clear buffer after rollback: {e}")


def enable_sql_audit(engine: Engine) -> None:
    """Enable SQL audit tracking for the given engine.

    This function ensures the module is loaded and @event.listens_for decorators
    are registered. The actual activation/deactivation is controlled by settings.audit
    in each listener via early return.

    Args:
        engine: SQLAlchemy engine (parameter kept for API compatibility)
    """
    logger.info("[AUDIT SQL] SQL audit listeners registered")
