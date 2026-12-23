"""
KPI schemas for homepage dashboard.
"""

from pydantic import Field

from app.schemas.base import APIModel


class KPIParams(APIModel):
    """Query parameters for KPI endpoint."""

    op_id: str = Field(..., description="SIREN de l'organisme public")


class KPIResponse(APIModel):
    """KPI response for homepage dashboard."""

    surface_plancher_totale: float = Field(
        ...,
        description="Surface plancher totale en m² (bâtiments avec surface définie uniquement)",
    )
    nombre_sites: int = Field(..., description="Nombre de sites")
    nombre_pdl: int = Field(..., description="Nombre de points de livraison")
    has_batiments_sans_surface: bool = Field(
        ..., description="True si l'OP a des bâtiments sans surface définie"
    )
    nombre_pdl_eau: int = Field(
        default=0,
        description=(
            "Nombre de compteurs d'eau parmi les points de livraison "
            "(« dont n compteur(s) d'eau »)"
        ),
    )
