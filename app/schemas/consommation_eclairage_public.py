"""Pydantic schemas for public lighting consumption.

Schemas for creating, updating, and retrieving public lighting consumption data.
"""

from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from app.schemas.base import APIModel


class ConsommationEclairagePublicListParams(APIModel):
    """Query parameters for listing public lighting consumptions."""

    op_id: str = Field(description="SIREN de l'organisme public")
    annee: int | None = Field(
        None, ge=2021, description="Filtrer par année (optionnel)"
    )


class ConsommationEclairagePublicCreate(APIModel):
    """Schema for creating/replacing public lighting consumption.

    All fields required in request.
    If (op_id, annee) exists → DELETE + INSERT (replacement).
    """

    op_id: str = Field(description="SIREN organisme")
    annee: int = Field(ge=2021, description="Année consommation (≥2021)")
    nombre_points_lumineux: int = Field(
        ge=0, description="Nombre de points lumineux (≥0)"
    )
    donnee_points_lumineux: float = Field(
        ge=0,
        le=999999999.99,
        description="Données pour tous les points lumineux (≥0, max 2 décimales)",
    )

    @model_validator(mode="after")
    def validate_annee_max(self) -> ConsommationEclairagePublicCreate:
        """Validate that year is not in the distant future.

        Allows current year + 1 to support data entry for upcoming year.
        """
        max_annee = datetime.now().year + 1
        if self.annee > max_annee:
            raise ValueError(
                f"L'année ne peut pas être supérieure à {max_annee} (année courante + 1)"
            )
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219400801",
                    "annee": 2024,
                    "nombrePointsLumineux": 150,
                    "donneePointsLumineux": 250.5,
                },
                {
                    "opId": "219400801",
                    "annee": 2025,
                    "nombrePointsLumineux": 200,
                    "donneePointsLumineux": 300.75,
                },
            ]
        }
    )


class ConsommationEclairagePublicUpdate(APIModel):
    """Schema for partial update of public lighting consumption.

    Updates only provided fields, others remain unchanged.
    """

    nombre_points_lumineux: int | None = Field(
        None, ge=0, description="Nombre de points lumineux à mettre à jour (optionnel)"
    )
    donnee_points_lumineux: float | None = Field(
        None,
        ge=0,
        le=999999999.99,
        description="Données à mettre à jour (optionnel, max 2 décimales)",
    )

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> ConsommationEclairagePublicUpdate:
        """At least one field must be provided for PATCH."""
        if not any(
            [
                self.nombre_points_lumineux is not None,
                self.donnee_points_lumineux is not None,
            ]
        ):
            raise ValueError(
                "Au moins un champ doit être fourni pour une mise à jour partielle"
            )
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nombrePointsLumineux": 160,
                },
                {
                    "donneePointsLumineux": 275.25,
                },
                {
                    "nombrePointsLumineux": 170,
                    "donneePointsLumineux": 280.5,
                },
            ]
        }
    )


class ConsommationEclairagePublicResponse(APIModel):
    """Response for public lighting consumption.

    Returns all fields including timestamps.
    """

    id: UUID
    op_id: str
    annee: int
    nombre_points_lumineux: int
    donnee_points_lumineux: float
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    "opId": "219400801",
                    "annee": 2024,
                    "nombrePointsLumineux": 150,
                    "donneePointsLumineux": 250.5,
                    "createdAt": "2024-01-15T10:30:00Z",
                    "updatedAt": "2024-01-15T10:30:00Z",
                }
            ]
        },
    )
