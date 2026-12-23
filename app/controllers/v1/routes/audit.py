"""Audit endpoints - Unified router for all audit log types.

Provides endpoints for:
- /audits/activities - Business activity audit logs (IPPER admin only)
- /audits/http-logs - HTTP request audit logs (IPPER admin only)
- /audits/sql-logs - SQL query audit logs (IPPER admin only)

Most endpoints require IPPER admin authentication (global role).
/audits/activities/by-site uses site-level authorization (any user
with read access to the site can view its activity history).
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.audit import AuditActivityNotFoundError
from app.models.audit.activity import AuditActivity
from app.models.audit.http import AuditHttpLog
from app.models.audit.sql import AuditSqlLog
from app.schemas.audit.activity import ActivityListParams, ActivityResponse
from app.schemas.audit.common.cleanup import CleanupResponse
from app.schemas.audit.http import HttpLogListParams, HttpLogResponse
from app.schemas.audit.sql import SqlLogListParams, SqlLogResponse, SqlLogStatsSummary
from app.schemas.pagination import PaginatedResponse
from app.services.audit import activity, http, sql
from app.services.authorization import authorize


router = APIRouter(prefix="/audits")


# ==========================================
# Activity Audit Endpoints
# ==========================================


@router.get(
    "/activities",
    response_model=PaginatedResponse[ActivityResponse],
    summary="List activity audit logs",
    description="Get paginated list of business activity audit logs with optional filters. Superuser only.",
)
async def list_activities(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    user_id: UUID | None = Query(None, description="Filter by user ID"),
    action: str | None = Query(
        None,
        description=(
            "Filter by action type (CREATE, UPDATE, DELETE, LINK, UNLINK, "
            "STATUS_CHANGE, IMPORT, LOGIN); LOGIN lists the logins alone, which "
            "are otherwise hidden unless include_logins is true"
        ),
    ),
    entity_type: str | None = Query(None, description="Filter by entity type"),
    entity_id: UUID | None = Query(None, description="Filter by specific entity ID"),
    op_id: str | None = Query(None, description="Filter by organization ID"),
    start_date: str | None = Query(
        None, description="Filter activities after this date (ISO format)"
    ),
    end_date: str | None = Query(
        None, description="Filter activities before this date (ISO format)"
    ),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=1000, description="Items per page"),
    include_logins: bool = Query(
        False,
        description=(
            "Include LOGIN events, hidden by default; action=LOGIN lists them alone"
        ),
    ),
) -> PaginatedResponse[ActivityResponse]:
    """List activity audit logs with filtering and pagination.

    Returns:
        Paginated response with activities, total count, and pagination info
    """

    start = datetime.fromisoformat(start_date) if start_date else None
    end = datetime.fromisoformat(end_date) if end_date else None

    filters = ActivityListParams(
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        op_id=op_id,
        start_date=start,
        end_date=end,
        page=page,
        page_size=page_size,
        include_logins=include_logins,
    )

    activities, total = await activity.get_activities(
        db,
        user_id=filters.user_id,
        action=filters.action,
        entity_type=filters.entity_type,
        entity_id=filters.entity_id,
        op_id=filters.op_id,
        start_date=filters.start_date,
        end_date=filters.end_date,
        page=filters.page,
        page_size=filters.page_size,
        include_logins=filters.include_logins,
    )

    return PaginatedResponse(
        items=[ActivityResponse.model_validate(activity) for activity in activities],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get(
    "/activities/by-entity",
    response_model=list[ActivityResponse],
    summary="Get activities for an entity",
    description="Get all activities for a specific entity (e.g., all changes to a building). Superuser only.",
)
async def list_activities_by_entity(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    entity_type: str = Query(
        ..., description="Type of entity (e.g., 'batiment', 'site')"
    ),
    entity_id: UUID = Query(..., description="UUID of the entity"),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of results"),
) -> list[AuditActivity]:
    """Get all activities for a specific entity.

    Useful for viewing the complete history of changes to an entity.

    Args:
        entity_type: Type of entity (e.g., 'batiment', 'site')
        entity_id: UUID of the entity
        limit: Maximum number of results

    Returns:
        List of activities ordered by most recent
    """
    return await activity.get_activities_by_entity(db, entity_type, entity_id)


@router.get(
    "/activities/by-site",
    response_model=list[ActivityResponse],
    summary="Get aggregated activity history for a site",
    description=(
        "Get all activity audit logs for a site, its bâtiments, and its PDLs "
        "(create/update/delete + link/unlink events), ordered most recent first. "
        "Requires read access to the site."
    ),
)
async def list_activities_by_site(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:site_id:Site",
    ),
    site_id: UUID = Query(..., description="UUID of the site"),
) -> list[AuditActivity]:
    """Get aggregated activity logs for a site and all its related entities.

    Returns all audit events touching the site itself, its bâtiments, and
    its PDLs (including PDL link/unlink events), ordered chronologically
    (most recent first).

    Authorization is resolved from the site's OP — any user with read access
    to the site can view its activity history.

    Args:
        site_id: Site UUID to aggregate activity for

    Returns:
        List of activity audit log entries
    """
    return await activity.get_activities_by_site(db, site_id)


@router.get(
    "/activities/by-request",
    response_model=list[ActivityResponse],
    summary="Get activities for a request",
    description="Get all activities that occurred during a specific HTTP request. Superuser only.",
)
async def list_activities_by_request(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    request_id: UUID = Query(..., description="HTTP request ID to filter by"),
) -> list[AuditActivity]:
    """Get all activities for a specific HTTP request.

    Useful for correlating business actions with HTTP requests.

    Args:
        request_id: HTTP request ID from audit_http_log

    Returns:
        List of activities for this request
    """
    return await activity.get_activities_by_request(db, request_id)


@router.get(
    "/activities/{activity_id}",
    response_model=ActivityResponse,
    summary="Get activity audit log by ID",
    description="Get a specific activity audit log entry. Superuser only.",
)
async def get_activity(
    activity_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
) -> AuditActivity:
    """Get a specific activity audit log by ID.

    Args:
        activity_id: Activity log entry ID

    Returns:
        Activity audit log entry

    Raises:
        HTTPException: 404 if activity not found
    """

    result = await activity.get_activity_by_id(db, activity_id)
    if not result:
        raise AuditActivityNotFoundError(activity_id)

    return result


# ==========================================
# HTTP Audit Endpoints
# ==========================================


@router.get(
    "/http-logs",
    response_model=PaginatedResponse[HttpLogResponse],
    summary="List HTTP audit logs",
    description="Get paginated list of HTTP request audit logs with optional filters. Superuser only.",
)
async def list_http_logs(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    user_id: UUID | None = Query(None, description="Filter by user ID"),
    method: str | None = Query(None, description="Filter by HTTP method"),
    path: str | None = Query(None, description="Filter by path (partial match)"),
    status_code: int | None = Query(None, description="Filter by exact status code"),
    min_status_code: int | None = Query(
        None, description="Filter by minimum status code (e.g., >= 400 for errors)"
    ),
    min_duration_ms: int | None = Query(
        None, description="Filter requests slower than this threshold (ms)"
    ),
    start_date: str | None = Query(
        None, description="Filter requests after this date (ISO format)"
    ),
    end_date: str | None = Query(
        None, description="Filter requests before this date (ISO format)"
    ),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=1000, description="Items per page"),
) -> PaginatedResponse[HttpLogResponse]:
    """List HTTP audit logs with filtering and pagination.

    Returns:
        Paginated response with logs, total count, and pagination info
    """

    start = datetime.fromisoformat(start_date) if start_date else None
    end = datetime.fromisoformat(end_date) if end_date else None

    filters = HttpLogListParams(
        user_id=user_id,
        method=method,
        path=path,
        status_code=status_code,
        min_status_code=min_status_code,
        min_duration_ms=min_duration_ms,
        start_date=start,
        end_date=end,
        page=page,
        page_size=page_size,
    )

    logs, total = await http.get_http_logs(
        db,
        user_id=filters.user_id,
        method=filters.method,
        path=filters.path,
        status_code=filters.status_code,
        min_status_code=filters.min_status_code,
        min_duration_ms=filters.min_duration_ms,
        start_date=filters.start_date,
        end_date=filters.end_date,
        page=filters.page,
        page_size=filters.page_size,
    )

    return PaginatedResponse(
        items=[HttpLogResponse.model_validate(log) for log in logs],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get(
    "/http/{log_id}",
    response_model=HttpLogResponse,
    summary="Get HTTP audit log by ID",
    description="Get a specific HTTP audit log entry. Superuser only.",
)
async def get_http_log(
    log_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
) -> AuditHttpLog:
    """Get a specific HTTP audit log by ID.

    Args:
        log_id: Log entry ID

    Returns:
        HTTP audit log entry

    Raises:
        HTTPException: 404 if log not found
    """

    log = await http.get_http_log_by_id(db, log_id)
    if not log:
        raise HTTPException(
            status_code=404, detail=f"HTTP audit log {log_id} not found"
        )

    return log


@router.get(
    "/http-logs/errors",
    response_model=list[HttpLogResponse],
    summary="Get HTTP error logs",
    description="Get recent HTTP error logs (status >= 400). Superuser only.",
)
async def list_http_errors(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of results"),
) -> list[AuditHttpLog]:
    """Get recent HTTP error logs (status >= 400).

    Args:
        limit: Maximum number of results

    Returns:
        List of error logs ordered by most recent
    """
    return await http.get_http_errors(db, limit)


@router.get(
    "/http-logs/slow-requests",
    response_model=list[HttpLogResponse],
    summary="Get slow HTTP requests",
    description="Get HTTP requests above a duration threshold. Superuser only.",
)
async def list_slow_http_requests(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    min_duration_ms: int = Query(
        1000, description="Minimum duration threshold in milliseconds"
    ),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of results"),
) -> list[AuditHttpLog]:
    """Get slow HTTP requests above a duration threshold.

    Args:
        min_duration_ms: Minimum duration threshold
        limit: Maximum number of results

    Returns:
        List of slow requests ordered by duration descending
    """
    return await http.get_slow_http_requests(db, min_duration_ms, limit)


# ==========================================
# SQL Audit Endpoints
# ==========================================


@router.get(
    "/sql-logs",
    response_model=PaginatedResponse[SqlLogResponse],
    summary="List SQL audit logs",
    description="Get paginated list of SQL audit logs with optional filters. Superuser only.",
)
async def list_sql_logs(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    request_id: UUID | None = Query(None, description="Filter by request ID"),
    user_id: UUID | None = Query(None, description="Filter by user ID"),
    operation: str | None = Query(None, description="Filter by SQL operation"),
    table_name: str | None = Query(None, description="Filter by table name"),
    min_duration_ms: float | None = Query(
        None, description="Filter queries slower than this threshold (ms)"
    ),
    start_date: str | None = Query(
        None, description="Filter queries after this date (ISO format)"
    ),
    end_date: str | None = Query(
        None, description="Filter queries before this date (ISO format)"
    ),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=1000, description="Items per page"),
) -> PaginatedResponse[SqlLogResponse]:
    """List SQL audit logs with filtering and pagination.

    Returns:
        Paginated response with logs, total count, and pagination info
    """
    # Parse dates if provided

    start = datetime.fromisoformat(start_date) if start_date else None
    end = datetime.fromisoformat(end_date) if end_date else None

    # Build filters (op_id removed)
    filters = SqlLogListParams(
        request_id=request_id,
        user_id=user_id,
        operation=operation,
        table_name=table_name,
        min_duration_ms=min_duration_ms,
        start_date=start,
        end_date=end,
        page=page,
        page_size=page_size,
    )

    # Get logs
    logs, total = await sql.get_sql_logs(db, filters)

    return PaginatedResponse(
        items=[SqlLogResponse.model_validate(log) for log in logs],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get(
    "/sql/{log_id}",
    response_model=SqlLogResponse,
    summary="Get SQL audit log by ID",
    description="Get a specific SQL audit log entry. Superuser only.",
)
async def get_sql_log(
    log_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
) -> AuditSqlLog:
    """Get a specific SQL audit log by ID.

    Args:
        log_id: Log entry ID

    Returns:
        SQL audit log entry

    Raises:
        HTTPException: 404 if log not found
    """

    log = await sql.get_sql_log_by_id(db, log_id)
    if not log:
        raise HTTPException(status_code=404, detail=f"SQL audit log {log_id} not found")

    return log


@router.get(
    "/sql-logs/by-request",
    response_model=list[SqlLogResponse],
    summary="Get SQL logs for a request",
    description="Get all SQL operations for a specific HTTP request. Superuser only.",
)
async def list_sql_logs_by_request(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    request_id: UUID = Query(..., description="HTTP request ID to filter by"),
) -> list[AuditSqlLog]:
    """Get all SQL logs for a specific HTTP request.

    Useful for correlating SQL operations with HTTP requests.

    Args:
        request_id: HTTP request ID from audit_http_log

    Returns:
        List of SQL logs for this request
    """
    return await sql.get_sql_logs_by_request(db, request_id)


@router.get(
    "/sql-logs/slow-queries",
    response_model=list[SqlLogResponse],
    summary="Get slow SQL queries",
    description="Get SQL queries above a duration threshold. Superuser only.",
)
async def list_slow_queries(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    min_duration_ms: float = Query(
        1000.0, description="Minimum duration threshold in milliseconds"
    ),
    limit: int = Query(100, ge=1, le=1000, description="Maximum number of results"),
) -> list[AuditSqlLog]:
    """Get slow SQL queries above a duration threshold.

    Args:
        min_duration_ms: Minimum duration threshold
        limit: Maximum number of results

    Returns:
        List of slow queries ordered by duration descending
    """
    return await sql.get_slow_queries(db, min_duration_ms, limit)


@router.get(
    "/sql-logs/stats",
    response_model=SqlLogStatsSummary,
    summary="Get SQL audit statistics",
    description="Get statistics summary for SQL operations. Superuser only.",
)
async def get_sql_stats(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    start_date: str | None = Query(
        None, description="Filter stats after this date (ISO format)"
    ),
    end_date: str | None = Query(
        None, description="Filter stats before this date (ISO format)"
    ),
) -> SqlLogStatsSummary:
    """Get SQL audit statistics for monitoring.

    Args:
        start_date: Filter stats after this date
        end_date: Filter stats before this date

    Returns:
        Statistics summary including operation counts, table counts, avg duration, slowest queries
    """

    start = datetime.fromisoformat(start_date) if start_date else None
    end = datetime.fromisoformat(end_date) if end_date else None

    return await sql.get_sql_stats(db, start, end)


# ==========================================
# Cleanup Endpoints (DELETE old technical logs only)
# ==========================================
#
# IMPORTANT: Activity logs are business audit data and MUST NOT be deleted.
# Only HTTP and SQL logs (technical monitoring data) can be cleaned up.
#
# Rationale:
# - Activity logs: Business audit trail (legal requirement, compliance, traceability)
# - HTTP logs: Technical monitoring (performance, debugging)
# - SQL logs: Technical monitoring (query performance, optimization)
#
# Deleting activity logs = loss of audit trail = compliance violation


@router.delete(
    "/http-logs/cleanup",
    response_model=CleanupResponse,
    summary="Delete old HTTP logs",
    description="Delete HTTP audit logs older than retention period (default: 1 month). Use 0 to delete all logs. Superuser only.",
)
async def delete_old_http_logs_endpoint(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.delete, ModuleEnum.administration, op_from="global"),
    retention_days: int = Query(
        30,
        ge=0,
        le=365,
        description="Retention period in days (default: 30, use 0 to delete all)",
    ),
) -> CleanupResponse:
    """Delete HTTP logs older than the retention period.

    This endpoint allows cleaning up old audit data to free up database space.
    By default, it deletes logs older than 30 days. Use retention_days=0 to delete all logs.

    Args:
        retention_days: Number of days to retain (logs older than this will be deleted, 0 = delete all)

    Returns:
        Dictionary with number of deleted records
    """

    retention_date = datetime.now(UTC) - timedelta(days=retention_days)
    deleted_count = await http.delete_old_http_logs(db, retention_date)

    return CleanupResponse(
        deleted_count=deleted_count,
        retention_date=retention_date,
        retention_days=retention_days,
    )


@router.delete(
    "/sql-logs/cleanup",
    response_model=CleanupResponse,
    summary="Delete old SQL logs",
    description="Delete SQL audit logs older than retention period (default: 1 month). Use 0 to delete all logs. Superuser only.",
)
async def delete_old_sql_logs_endpoint(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.delete, ModuleEnum.administration, op_from="global"),
    retention_days: int = Query(
        30,
        ge=0,
        le=365,
        description="Retention period in days (default: 30, use 0 to delete all)",
    ),
) -> CleanupResponse:
    """Delete SQL logs older than the retention period.

    This endpoint allows cleaning up old audit data to free up database space.
    By default, it deletes logs older than 30 days. Use retention_days=0 to delete all logs.

    Args:
        retention_days: Number of days to retain (logs older than this will be deleted, 0 = delete all)

    Returns:
        Dictionary with number of deleted records
    """

    retention_date = datetime.now(UTC) - timedelta(days=retention_days)
    deleted_count = await sql.delete_old_sql_logs(db, retention_date)

    return CleanupResponse(
        deleted_count=deleted_count,
        retention_date=retention_date,
        retention_days=retention_days,
    )
