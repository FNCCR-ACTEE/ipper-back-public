"""Pydantic schemas for user-OP favorites."""

from uuid import UUID

from pydantic import Field

from app.schemas.base import APIModel


# Request Schemas
class ReplaceUserFavoritesBatch(APIModel):
    """Request to replace user favorites in batch (complete sync)."""

    op_ids: list[str] = Field(
        ...,
        description="List of organization SIRENs to set as favorites (empty list removes all)",
    )


# Response Schemas
class UserFavoriteBase(APIModel):
    """Base schema for a favorite organization."""

    id: str = Field(..., description="SIREN of the organization")
    nom: str = Field(..., description="Name of the organization")
    siren: str = Field(..., description="SIREN of the organization (alias for id)")


class UserFavoriteResponse(APIModel):
    """Response schema for list of user's favorite organizations."""

    user_id: UUID = Field(..., description="UUID of the user")
    favorites: list[UserFavoriteBase] = Field(
        default_factory=list,
        description="List of favorite organizations",
    )
    total: int = Field(..., description="Total number of favorites")


class ReplaceUserFavoritesBatchResponse(APIModel):
    """Response schema for favorite batch update operations."""

    success: bool = Field(..., description="Whether the operation succeeded")
    added_count: int | None = Field(
        None,
        description="Number of favorites added (for batch operations)",
    )
    deleted_count: int | None = Field(
        None,
        description="Number of favorites deleted (for batch operations)",
    )
