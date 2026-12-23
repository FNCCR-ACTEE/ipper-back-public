"""Pydantic schemas for audit log cleanup endpoints."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import APIModel


class CleanupResponse(APIModel):
    """Result of an audit log cleanup operation.

    Returned by the HTTP and SQL log cleanup endpoints.
    """

    deleted_count: int = Field(..., description="Number of deleted log entries")
    retention_date: datetime = Field(
        ..., description="Logs older than this date were deleted"
    )
    retention_days: int = Field(..., description="Retention period in days")
