"""Shared Pydantic schemas for PDL annual aggregations.

The consumption and delivery annual-aggregation endpoints expose a list of
these objects so frontends can draw yearly charts without any aggregation
logic of their own. The shared base carries the year and the resolved
quantity; each endpoint schema completes it with its own status vocabulary
(a dedicated enum, so the OpenAPI of one endpoint never advertises the
other's values) and its own detail: the month-level gaps for consumptions,
the number of deliveries for deliveries.
"""

from typing import Annotated

from pydantic import ConfigDict, Field

from app.enums.agregation_annuelle_statut import (
    ConsommationAgregationStatutEnum,
    LivraisonAgregationStatutEnum,
)
from app.schemas.ajustement_climatique import AjustementSchema
from app.schemas.base import APIModel


class AgregationAnnuelleSchema(APIModel):
    """Annual aggregation of resolved values for a PDL (shared base)."""

    annee: int = Field(description="Année de l'agrégation")
    quantite: float = Field(
        description="Somme des valeurs résolues sur l'année (0 si aucune valeur)"
    )
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "quantite convertie en kWh d'énergie finale (annexe I de l'arrêté du "
            "10 avril 2020), même proratisation, arrondie une fois à 2 décimales ; "
            "null dès qu'une ligne de l'année n'a pas de facteur de conversion"
        ),
    )
    quantite_ajustee: float | None = Field(
        default=None,
        description=(
            "Somme des valeurs de l'année ajustées au climat (chaque ligne × le "
            "facteur de sa période), même proratisation ; null dès qu'une ligne "
            "de l'année n'a pas de facteur ou qu'aucune valeur n'est renseignée"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "quantite_ajustee convertie en kWh d'énergie finale : conversion puis "
            "ajustement climatique, les deux facteurs se multiplient ; null sans "
            "facteur de conversion ou sans facteur d'ajustement"
        ),
    )
    ajustement: AjustementSchema | None = Field(
        default=None,
        description="Facteur annuel appliqué et flags de la station, ou raison de l'absence",
    )


class ConsommationAgregationAnnuelleSchema(AgregationAnnuelleSchema):
    """Annual aggregation of resolved consumptions for a network PDL.

    Extends the shared annual-aggregation base with the computed ``statut``
    (consumption-only vocabulary) and the months driving it: the expected
    months without a resolved value (``donnee_manquante``) and the months
    holding an unresolved manual/API conflict (``conflit``). Both lists are
    exposed in every case, sorted ascending.
    """

    statut: ConsommationAgregationStatutEnum = Field(
        description=(
            "Statut calculé de l'année : 'renseignee', 'annee_en_cours', "
            "'conflit' ou 'donnee_manquante' ('donnee_manquante' prend le "
            "dessus sur 'conflit')"
        )
    )
    mois_manquants: list[Annotated[int, Field(ge=1, le=12)]] = Field(
        default_factory=list,
        description="Mois attendus de l'année sans valeur résolue (1-12), triés croissants",
    )
    mois_en_conflit: list[Annotated[int, Field(ge=1, le=12)]] = Field(
        default_factory=list,
        description=(
            "Mois de l'année avec un conflit manuel/API non arbitré (1-12), "
            "triés croissants"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "annee": 2025,
                    "quantite": 14520.35,
                    "quantiteKwh": 13068.32,
                    "statut": "renseignee",
                    "moisManquants": [],
                    "moisEnConflit": [],
                    "quantiteAjustee": 15811.2,
                    "quantiteKwhAjustee": 14230.08,
                    "ajustement": {
                        "facteur": 1.0889,
                        "motifAbsence": None,
                        "estComplet": True,
                        "stationMeteoId": "01089001",
                        "stationNom": "Ambérieu-en-Bugey",
                        "statutNormale": "complete",
                        "estStationRemplacee": False,
                    },
                },
                {
                    "annee": 2026,
                    "quantite": 5230.5,
                    "quantiteKwh": 4707.45,
                    "statut": "donnee_manquante",
                    "moisManquants": [6, 7, 8, 9, 10, 11, 12],
                    "moisEnConflit": [3],
                },
            ]
        }
    )


class LivraisonAgregationAnnuelleSchema(AgregationAnnuelleSchema):
    """Annual aggregation of deliveries for a PDL.

    Extends the shared annual aggregation with the computed ``statut``
    (delivery-only vocabulary) and the number of deliveries recorded on
    the year (0 for a year without delivery). The climatic adjustment of
    the base applies to each delivery the factor of its delivery month.
    """

    statut: LivraisonAgregationStatutEnum = Field(
        description=(
            "Statut calculé de l'année : 'renseignee', 'annee_en_cours' ou "
            "'aucune_livraison'"
        )
    )
    nombre_livraisons: int = Field(
        description="Nombre de livraisons enregistrées sur l'année (0 si aucune)", ge=0
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "annee": 2025,
                    "quantite": 1800.0,
                    "quantiteKwh": 17946.0,
                    "quantiteAjustee": 1960.2,
                    "quantiteKwhAjustee": 19543.19,
                    "statut": "renseignee",
                    "nombreLivraisons": 2,
                },
                {
                    "annee": 2026,
                    "quantite": 0.0,
                    "quantiteKwh": 0.0,
                    "statut": "annee_en_cours",
                    "nombreLivraisons": 0,
                },
            ]
        }
    )
