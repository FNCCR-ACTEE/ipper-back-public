"""HTTP audit query service for retrieving and analyzing HTTP logs.

Provides query functions for HTTP audit log endpoints (IPPER admin only).

user_name is denormalized on the audit_http_log rows at write time, so reads
here never enrich at runtime.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.http import AuditHttpLog
from app.services.audit.retention import (
    DEFAULT_PURGE_BATCH_SIZE,
    delete_old_logs,
)


async def get_http_logs(
    db: AsyncSession,
    user_id: UUID | None = None,
    method: str | None = None,
    path: str | None = None,
    status_code: int | None = None,
    min_status_code: int | None = None,
    min_duration_ms: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[AuditHttpLog], int]:
    """Get HTTP audit logs with filtering and pagination.

    Args:
        db: Async DB session
        user_id: Filter by user ID
        method: Filter by HTTP method (GET, POST, etc.)
        path: Filter by path (partial match)
        status_code: Filter by exact status code
        min_status_code: Filter by minimum status code (e.g., >= 400 for errors)
        min_duration_ms: Filter requests slower than this threshold (ms)
        start_date: Filter requests after this date
        end_date: Filter requests before this date
        page: Page number (1-indexed)
        page_size: Items per page

    Returns:
        Tuple of (http_logs, total_count)
    """
    # Base query
    query = select(AuditHttpLog)

    # Apply filters
    if user_id:
        query = query.where(AuditHttpLog.user_id == user_id)
    if method:
        query = query.where(AuditHttpLog.method == method.upper())
    if path:
        query = query.where(AuditHttpLog.path.ilike(f"%{path}%"))
    if status_code:
        query = query.where(AuditHttpLog.status_code == status_code)
    if min_status_code:
        query = query.where(AuditHttpLog.status_code >= min_status_code)
    if min_duration_ms:
        query = query.where(AuditHttpLog.duration_ms >= min_duration_ms)
    if start_date:
        query = query.where(AuditHttpLog.created_at >= start_date)
    if end_date:
        query = query.where(AuditHttpLog.created_at <= end_date)

    # Count total
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar_one()

    # Apply pagination and ordering
    query = query.order_by(AuditHttpLog.created_at.desc())
    query = query.limit(page_size).offset((page - 1) * page_size)

    # Execute
    result = await db.execute(query)
    logs = list(result.scalars().all())

    return logs, total


async def get_http_log_by_id(db: AsyncSession, log_id: UUID) -> AuditHttpLog | None:
    """Get a specific HTTP log by ID.

    Args:
        db: Async DB session
        log_id: Log entry ID (UUID)

    Returns:
        AuditHttpLog or None if not found
    """
    stmt = select(AuditHttpLog).where(AuditHttpLog.id == log_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_http_errors(db: AsyncSession, limit: int = 100) -> list[AuditHttpLog]:
    """Get recent HTTP error logs (status >= 400).

    Args:
        db: Async DB session
        limit: Maximum number of results

    Returns:
        List of error logs ordered by most recent
    """
    stmt = (
        select(AuditHttpLog)
        .where(AuditHttpLog.status_code >= 400)
        .order_by(AuditHttpLog.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_slow_http_requests(
    db: AsyncSession, min_duration_ms: int, limit: int = 100
) -> list[AuditHttpLog]:
    """Get slow HTTP requests above a duration threshold.

    Args:
        db: Async DB session
        min_duration_ms: Minimum duration threshold in milliseconds
        limit: Maximum number of results

    Returns:
        List of slow requests ordered by duration descending
    """
    stmt = (
        select(AuditHttpLog)
        .where(AuditHttpLog.duration_ms >= min_duration_ms)
        .order_by(AuditHttpLog.duration_ms.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def delete_old_http_logs(
    db: AsyncSession,
    retention_date: datetime,
    batch_size: int = DEFAULT_PURGE_BATCH_SIZE,
) -> int:
    """Delete HTTP logs older than or equal to the retention date, by batches.

    Args:
        db: Async DB session
        retention_date: Delete all HTTP logs created before or at this date
        batch_size: Rows deleted per committed batch

    Returns:
        Number of deleted records
    """
    return await delete_old_logs(db, AuditHttpLog, retention_date, batch_size)
