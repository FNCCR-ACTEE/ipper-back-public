"""Pydantic schemas for HTTP audit log endpoints."""

from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from uuid import UUID

from pydantic import Field, field_validator

from app.schemas.base import APIModel


class HttpLogResponse(APIModel):
    """HTTP audit log response schema.

    Returned by list/get endpoints for HTTP audit logs.
    """

    id: UUID = Field(..., description="Log entry ID")
    user_id: UUID | None = Field(
        None, description="Authenticated user (NULL if unauthenticated request)"
    )
    user_name: str | None = Field(
        None, description="User full name (e.g., 'Hamza DIOUANE')"
    )
    method: str = Field(..., description="HTTP method (GET, POST, PUT, etc.)")
    path: str = Field(..., description="Request path (/api/v1/batiments/...)")
    query_params: str | None = Field(None, description="Query parameters")
    request_body: dict | None = Field(None, description="Request body (JSON)")
    status_code: int = Field(..., description="HTTP status code (200, 404, etc.)")
    response_body: dict | None = Field(None, description="Response body (JSON)")
    duration_ms: int = Field(..., description="Request duration in milliseconds")
    ip_address: str | None = Field(None, description="Client IP address")
    user_agent: str | None = Field(None, description="Client User-Agent")
    created_at: datetime = Field(..., description="Timestamp when request occurred")

    @field_validator("ip_address", mode="before")
    @classmethod
    def validate_ip_address(
        cls, value: str | IPv4Address | IPv6Address | None
    ) -> str | None:
        """Convert PostgreSQL INET type (IPv4Address/IPv6Address) to string.

        PostgreSQL INET column returns Python ipaddress objects that need
        to be converted to strings before validation.
        """
        if value is None:
            return None
        return str(value)


class HttpLogListParams(APIModel):
    """Filters for querying HTTP audit logs.

    All filters are optional and can be combined.
    """

    user_id: UUID | None = Field(None, description="Filter by user ID")
    method: str | None = Field(None, description="Filter by HTTP method")
    path: str | None = Field(None, description="Filter by path (partial match)")
    status_code: int | None = Field(None, description="Filter by exact status code")
    min_status_code: int | None = Field(
        None, description="Filter by minimum status code (e.g., >= 400 for errors)"
    )
    min_duration_ms: int | None = Field(
        None, description="Filter requests slower than this threshold (ms)"
    )
    start_date: datetime | None = Field(
        None, description="Filter requests after this date"
    )
    end_date: datetime | None = Field(
        None, description="Filter requests before this date"
    )
    page: int = Field(1, ge=1, description="Page number (1-indexed)")
    page_size: int = Field(50, ge=1, le=1000, description="Items per page")
