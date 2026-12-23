"""Pydantic schemas for user view filters."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import ConfigDict, Field

from app.ressources.string import IS_HIDDEN_NON_NULL
from app.schemas.base import APIModel, none_forbidden


class UserViewFilterBase(APIModel):
    """Base schema for user view filter with common fields."""

    name: str = Field(..., max_length=100, description="Display name for the filter")
    icon: str | None = Field(
        None, max_length=30, description="Icon identifier for UI display"
    )
    filters: dict[str, Any] = Field(
        default_factory=dict,
        description="Filter configuration (permissive dict structure)",
    )
    position: int | None = Field(
        None,
        ge=0,
        description="Display order of the view (ascending); null = listed last",
    )
    is_hidden: bool = Field(False, description="Whether the view is hidden by the user")


class UserViewFilterCreate(UserViewFilterBase):
    """Schema for creating a new view filter.

    Includes op_id to specify which organisation this filter belongs to.
    """

    op_id: str = Field(..., description="SIREN of the organisme public")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Sites administratifs vérifiés",
                    "icon": "business",
                    "opId": "219400801",
                    "filters": {
                        "usagePrincipal": {
                            "operator": "in",
                            "value": ["administratif", "ENSEIGNEMENT"],
                        },
                        "surfaceTotale": {"operator": "gte", "value": 500},
                        "estVerifie": {"operator": "is", "value": True},
                    },
                },
                {
                    "name": "Sites sans adresse",
                    "icon": "location_off",
                    "opId": "219400801",
                    "filters": {
                        "adresse": {"operator": "is_empty"},
                        "commune": {"operator": "contains", "value": "Paris"},
                    },
                },
                {
                    "name": "PDL Gaz avec forte consommation",
                    "icon": "local_fire_department",
                    "opId": "219400801",
                    "filters": {
                        "typeEnergie": {"operator": "in", "value": ["gaz_naturel"]},
                        "consommationAnnuelle": {"operator": "gte", "value": 50000},
                        "mandatStatus": {"operator": "is_not", "value": "REFUSE"},
                        "identifiantInterne": {"operator": "is_not_empty"},
                    },
                },
            ]
        }
    )


class UserViewFilterUpdate(APIModel):
    """Schema for updating an existing view filter.

    All fields are optional to support partial updates.
    """

    name: str | None = Field(
        None, max_length=100, description="Display name for the filter"
    )
    icon: str | None = Field(
        None, max_length=30, description="Icon identifier for UI display"
    )
    filters: dict[str, Any] | None = Field(
        None,
        description="Filter configuration (permissive dict structure)",
    )
    position: int | None = Field(
        None,
        ge=0,
        description="Display order of the view (ascending); null = listed last",
    )
    is_hidden: Annotated[bool | None, none_forbidden(IS_HIDDEN_NON_NULL)] = Field(
        None, description="Whether the view is hidden by the user"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Sites vérifiés avec grande surface",
                    "filters": {
                        "estVerifie": {"operator": "is", "value": True},
                        "surfaceTotale": {"operator": "gte", "value": 1000},
                        "adresse": {"operator": "is_not_empty"},
                    },
                },
                {
                    "icon": "tune",
                },
                {
                    "position": 2,
                    "isHidden": True,
                },
                {
                    "name": "PDL Électricité actifs",
                    "icon": "electric_bolt",
                    "filters": {
                        "typeEnergie": {"operator": "in", "value": ["electricite"]},
                        "mandatStatus": {"operator": "is_not", "value": "REFUSE"},
                        "identifiantInterne": {"operator": "contains", "value": "PDL"},
                        "puissanceSouscrite": {"operator": "gte", "value": 9},
                    },
                },
            ]
        }
    )


class UserViewFilterListParams(APIModel):
    """Query parameters for listing view filters."""

    op_id: str = Field(..., description="SIREN of the organisme public")


class UserViewFilterResponse(UserViewFilterBase):
    """Response schema for a user view filter."""

    id: UUID = Field(..., description="Unique identifier for the view filter")
    user_id: UUID = Field(..., description="UUID of the user who created this filter")
    op_id: str = Field(..., description="SIREN of the organisme public")

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "c84fd94b-d08f-4c7f-bf9e-874d76ea4501",
                    "userId": "a1b2c3d4-e5f6-4a5b-9c8d-7e6f5a4b3c2d",
                    "opId": "219400801",
                    "name": "Sites administratifs vérifiés",
                    "icon": "business",
                    "filters": {
                        "usagePrincipal": {
                            "operator": "in",
                            "value": ["administratif", "ENSEIGNEMENT"],
                        },
                        "surfaceTotale": {"operator": "gte", "value": 500},
                        "estVerifie": {"operator": "is", "value": True},
                        "adresse": {"operator": "is_not_empty"},
                    },
                },
                {
                    "id": "f1e2d3c4-b5a6-4789-9012-3456789abcde",
                    "userId": "a1b2c3d4-e5f6-4a5b-9c8d-7e6f5a4b3c2d",
                    "opId": "219400801",
                    "name": "Sites avec commune contenant Paris",
                    "icon": "location_city",
                    "filters": {
                        "commune": {"operator": "contains", "value": "Paris"},
                        "adresse": {"operator": "is_not_empty"},
                    },
                },
                {
                    "id": "9a8b7c6d-5e4f-3210-abcd-ef1234567890",
                    "userId": "b2c3d4e5-f6a7-5b8c-0d9e-8f9a0b1c2d3e",
                    "opId": "219400801",
                    "name": "PDL Électricité actifs",
                    "icon": "electric_bolt",
                    "filters": {
                        "typeEnergie": {"operator": "in", "value": ["electricite"]},
                        "puissanceSouscrite": {"operator": "gte", "value": 36},
                        "mandatStatus": {"operator": "is_not", "value": "REFUSE"},
                        "identifiantInterne": {"operator": "is_not_empty"},
                    },
                },
            ]
        },
    )
