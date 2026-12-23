"""SQL audit query service for retrieving and analyzing SQL logs.

Provides query functions for SQL audit log endpoints (IPPER admin only).
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.sql import AuditSqlLog
from app.schemas.audit.sql import SqlLogListParams, SqlLogStatsSummary
from app.services.audit.retention import (
    DEFAULT_PURGE_BATCH_SIZE,
    delete_old_logs,
)


async def get_sql_logs(
    db: AsyncSession, filters: SqlLogListParams
) -> tuple[list[AuditSqlLog], int]:
    """Get SQL audit logs with filtering and pagination.

    Args:
        db: Async DB session
        filters: Filter criteria and pagination

    Returns:
        Tuple of (logs, total_count)
    """
    # Base query
    query = select(AuditSqlLog)

    # Apply filters
    if filters.request_id:
        query = query.where(AuditSqlLog.request_id == filters.request_id)
    if filters.user_id:
        query = query.where(AuditSqlLog.user_id == filters.user_id)
    if filters.operation:
        query = query.where(AuditSqlLog.operation == filters.operation.upper())
    if filters.table_name:
        query = query.where(AuditSqlLog.table_name == filters.table_name.lower())
    if filters.min_duration_ms:
        query = query.where(AuditSqlLog.duration_ms >= filters.min_duration_ms)
    if filters.start_date:
        query = query.where(AuditSqlLog.created_at >= filters.start_date)
    if filters.end_date:
        query = query.where(AuditSqlLog.created_at <= filters.end_date)

    # Count total
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar_one()

    # Apply pagination and ordering
    query = query.order_by(AuditSqlLog.created_at.desc())
    query = query.limit(filters.page_size).offset(
        (filters.page - 1) * filters.page_size
    )

    # Execute
    result = await db.execute(query)
    logs = list(result.scalars().all())

    return logs, total


async def get_sql_log_by_id(db: AsyncSession, log_id: UUID) -> AuditSqlLog | None:
    """Get a specific SQL audit log by ID.

    Args:
        db: Async DB session
        log_id: Log entry ID (UUID)

    Returns:
        AuditSqlLog or None if not found
    """
    stmt = select(AuditSqlLog).where(AuditSqlLog.id == log_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_sql_logs_by_request(
    db: AsyncSession, request_id: UUID
) -> list[AuditSqlLog]:
    """Get all SQL logs for a specific HTTP request.

    Useful for correlating SQL operations with HTTP requests.

    Args:
        db: Async DB session
        request_id: HTTP request ID from audit_http_log

    Returns:
        List of SQL logs for this request (can be empty)
    """
    stmt = (
        select(AuditSqlLog)
        .where(AuditSqlLog.request_id == request_id)
        .order_by(AuditSqlLog.created_at)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_slow_queries(
    db: AsyncSession, min_duration_ms: float, limit: int = 100
) -> list[AuditSqlLog]:
    """Get slow SQL queries above a duration threshold.

    Args:
        db: Async DB session
        min_duration_ms: Minimum duration threshold in milliseconds
        limit: Maximum number of results

    Returns:
        List of slow queries ordered by duration descending
    """
    stmt = (
        select(AuditSqlLog)
        .where(AuditSqlLog.duration_ms >= min_duration_ms)
        .order_by(AuditSqlLog.duration_ms.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_sql_stats(
    db: AsyncSession,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> SqlLogStatsSummary:
    """Get SQL audit statistics for monitoring.

    Args:
        db: Async DB session
        start_date: Filter stats after this date
        end_date: Filter stats before this date

    Returns:
        Statistics summary
    """
    # Base query for filtered data
    base_query = select(AuditSqlLog)
    if start_date:
        base_query = base_query.where(AuditSqlLog.created_at >= start_date)
    if end_date:
        base_query = base_query.where(AuditSqlLog.created_at <= end_date)

    # Total queries
    count_query = select(func.count()).select_from(base_query.subquery())
    total_result = await db.execute(count_query)
    total_queries = total_result.scalar_one()

    # Operations count
    operations_query = (
        select(AuditSqlLog.operation, func.count(AuditSqlLog.id))
        .select_from(base_query.subquery())
        .group_by(AuditSqlLog.operation)
    )
    operations_result = await db.execute(operations_query)
    operations_count = {op: count for op, count in operations_result.all()}

    # Tables count
    tables_query = (
        select(AuditSqlLog.table_name, func.count(AuditSqlLog.id))
        .select_from(base_query.subquery())
        .where(AuditSqlLog.table_name.isnot(None))
        .group_by(AuditSqlLog.table_name)
    )
    tables_result = await db.execute(tables_query)
    tables_count = {table: count for table, count in tables_result.all()}

    # Average duration
    avg_query = select(func.avg(AuditSqlLog.duration_ms)).select_from(
        base_query.subquery()
    )
    avg_result = await db.execute(avg_query)
    avg_duration = avg_result.scalar_one() or 0.0

    # Top 10 slowest queries
    slowest_query = base_query.order_by(AuditSqlLog.duration_ms.desc()).limit(10)
    slowest_result = await db.execute(slowest_query)
    slowest_queries = list(slowest_result.scalars().all())

    return SqlLogStatsSummary(
        total_queries=total_queries,
        operations_count=operations_count,
        tables_count=tables_count,
        avg_duration_ms=round(avg_duration, 2),
        slowest_queries=slowest_queries,
    )


async def delete_old_sql_logs(
    db: AsyncSession,
    retention_date: datetime,
    batch_size: int = DEFAULT_PURGE_BATCH_SIZE,
) -> int:
    """Delete SQL logs older than or equal to the retention date, by batches.

    Args:
        db: Async DB session
        retention_date: Delete all SQL logs created before or at this date
        batch_size: Rows deleted per committed batch

    Returns:
        Number of deleted records
    """
    return await delete_old_logs(db, AuditSqlLog, retention_date, batch_size)
