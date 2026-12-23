"""Shared Pydantic schemas for PDL KPIs.

These building blocks are reused by both the consumption and delivery KPI
responses so that the frontend gets a single, consistent structure:

- ``anneeCourante``: current-period totals (quantity, cost, unit, coverage)
- ``dernierReleve``: latest recorded entry

See ``app.schemas.consommation_pdl`` and ``app.schemas.livraison_pdl`` for the
domain-specific responses that compose these schemas.
"""

from datetime import date
from uuid import UUID

from pydantic import Field

from app.schemas.base import APIModel


class PDLKpiParams(APIModel):
    """Query parameters for PDL KPI endpoints."""

    pdl_id: UUID = Field(description="ID du PDL")


class KPICouvertureSchema(APIModel):
    """Coverage period used for the current-period KPI computation."""

    du: date = Field(description="Début de la période de couverture")
    au: date = Field(description="Fin de la période de couverture")


class KPIAnneeCouranteSchema(APIModel):
    """Current-period totals for a PDL (quantity, cost, unit and coverage)."""

    quantite: float = Field(description="Somme des quantités sur la période")
    quantite_ajustee: float | None = Field(
        default=None,
        description=(
            "Somme des quantités ajustées au climat sur la période (consommations "
            "réseau seulement) ; null dès qu'un mois n'a pas de facteur"
        ),
    )
    cout: float = Field(description="Somme des coûts (€ TTC) sur la période")
    unite: str = Field(description="Unité de mesure (issue du PDL, ex: 'kwh', 'kg')")
    couverture: KPICouvertureSchema = Field(
        description="Période de couverture utilisée pour le calcul"
    )


class KPIDernierReleveSchema(APIModel):
    """Latest entry recorded for a PDL."""

    annee: int = Field(description="Année de la dernière saisie")
    mois: int = Field(description="Mois de la dernière saisie (1-12)")
    quantite: float = Field(description="Quantité saisie")
    cout: float | None = Field(
        default=None,
        description=(
            "Coût saisi (€ TTC), null si non renseigné"
            " ou si le relevé est issu d'une API"
        ),
    )
    libelle: str = Field(
        description=(
            "Libellé mois/année (ex: 'mai 2026'), ou 'Année 2024' pour un total"
            " annuel importé"
        )
    )
    unite: str = Field(description="Unité de mesure (issue du PDL, ex: 'kwh', 'kg')")
