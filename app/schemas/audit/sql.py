"""Pydantic schemas for SQL audit log endpoints."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.schemas.base import APIModel


class SqlLogResponse(APIModel):
    """SQL audit log response schema.

    Returned by list/get endpoints for SQL audit logs.
    """

    id: UUID = Field(..., description="Log entry ID")
    request_id: UUID | None = Field(
        None, description="Correlation with HTTP request and activity logs"
    )
    user_id: UUID | None = Field(
        None, description="User who triggered the query (NULL for system operations)"
    )
    operation: str = Field(
        ..., description="SQL operation (INSERT, UPDATE, DELETE, etc.)"
    )
    table_name: str | None = Field(None, description="Table affected by the operation")
    statement: str = Field(..., description="SQL query executed (parameterized)")
    parameters: dict | None = Field(None, description="Query parameters as JSON")
    rows_affected: int | None = Field(None, description="Number of rows affected")
    duration_ms: float = Field(
        ..., description="Query execution duration in milliseconds"
    )
    connection_info: str | None = Field(
        None, description="Connection URL without credentials"
    )
    created_at: datetime = Field(..., description="Timestamp when query was executed")


class SqlLogListParams(APIModel):
    """Filters for querying SQL audit logs.

    All filters are optional and can be combined.
    """

    request_id: UUID | None = Field(
        None, description="Filter by request ID (correlation)"
    )
    user_id: UUID | None = Field(None, description="Filter by user ID")
    operation: str | None = Field(
        None, description="Filter by SQL operation (INSERT, UPDATE, DELETE, etc.)"
    )
    table_name: str | None = Field(None, description="Filter by table name")
    min_duration_ms: float | None = Field(
        None, description="Filter queries slower than this threshold (ms)"
    )
    start_date: datetime | None = Field(
        None, description="Filter queries after this date"
    )
    end_date: datetime | None = Field(
        None, description="Filter queries before this date"
    )
    page: int = Field(1, ge=1, description="Page number (1-indexed)")
    page_size: int = Field(50, ge=1, le=1000, description="Items per page")


class SqlLogStatsSummary(APIModel):
    """SQL audit statistics for monitoring and investigation."""

    total_queries: int = Field(..., description="Total number of queries")
    operations_count: dict[str, int] = Field(..., description="Count by operation type")
    tables_count: dict[str, int] = Field(..., description="Count by table name")
    avg_duration_ms: float = Field(..., description="Average query duration")
    slowest_queries: list[SqlLogResponse] = Field(
        ..., description="Top 10 slowest queries"
    )
