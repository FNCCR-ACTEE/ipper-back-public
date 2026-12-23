"""Pydantic schemas for activity audit log endpoints."""

from datetime import datetime
from uuid import UUID

from pydantic import Field, field_serializer

from app.enums.audit_source import AuditSourceEnum
from app.schemas.base import APIModel
from app.utils.case import camelize_dict_keys


class ActivityResponse(APIModel):
    """Activity audit log response schema.

    Returned by list/get endpoints for activity audit logs.
    """

    id: UUID = Field(..., description="Log entry ID")
    user_id: UUID | None = Field(
        None, description="User who performed the action (None for system actions)"
    )
    user_name: str | None = Field(
        None, description="User full name (e.g., 'Hamza DIOUANE')"
    )
    source: AuditSourceEnum | None = Field(
        None, description="Where the action came from (ui, mcp, partner, system)"
    )
    action: str = Field(..., description="Action type (CREATE, UPDATE, DELETE, etc.)")
    entity_type: str = Field(..., description="Entity type (batiment, site, pdl, etc.)")
    entity_id: UUID = Field(..., description="UUID of the affected entity")
    description: str = Field(..., description="Human-readable description in French")
    old_values: dict | None = Field(None, description="Values before modification")
    new_values: dict | None = Field(None, description="Values after modification")
    reason: str | None = Field(None, description="User-provided reason (optional)")
    request_id: UUID | None = Field(None, description="Correlation with HTTP request")
    op_id: str | None = Field(
        None, description="Organization ID (SIREN) for multi-tenant filtering"
    )
    op_name: str | None = Field(
        None, description="Organization name (e.g., 'Mairie de Paris')"
    )
    entity_name: str | None = Field(
        None,
        description="Human-readable name of the affected entity (site nom, batiment nom, PDL identifier)",
    )
    parent_entity_type: str | None = Field(
        None, description="Type of the parent entity (e.g., 'site' for a batiment)"
    )
    parent_entity_id: UUID | None = Field(
        None, description="UUID of the parent entity (enables site aggregation)"
    )
    parent_entity_name: str | None = Field(
        None, description="Human-readable name of the parent entity"
    )
    created_at: datetime = Field(..., description="Timestamp when action occurred")

    @field_serializer("old_values", "new_values")
    def _camelize_values_keys(self, value: dict | None) -> dict | None:
        """Expose stored DB column names as camelCase keys in the API."""
        if value is None:
            return None
        return camelize_dict_keys(value)


class ActivityListParams(APIModel):
    """Filters for querying activity audit logs.

    All filters are optional and can be combined.
    """

    user_id: UUID | None = Field(None, description="Filter by user ID")
    action: str | None = Field(None, description="Filter by action type")
    entity_type: str | None = Field(None, description="Filter by entity type")
    entity_id: UUID | None = Field(None, description="Filter by specific entity ID")
    op_id: str | None = Field(None, description="Filter by organization ID")
    start_date: datetime | None = Field(
        None, description="Filter activities after this date"
    )
    end_date: datetime | None = Field(
        None, description="Filter activities before this date"
    )
    page: int = Field(1, ge=1, description="Page number (1-indexed)")
    page_size: int = Field(50, ge=1, le=1000, description="Items per page")
    include_logins: bool = Field(
        False, description="Include LOGIN events, hidden unless action=LOGIN"
    )
