"""Pydantic schemas for the grouped site view of PDL consumptions and deliveries.

``GET /sites/{site_id}/consommations`` returns one item per PDL attached to
the site, whatever its class: network PDLs carry their prorated monthly and
annual consumptions, off-network PDLs their prorated monthly and annual
deliveries. The two shapes share the ``PDLAffecteSiteBase`` header and are
discriminated by ``energyClass``, so the front-end can iterate a single list.
Every value is exactly the one exposed by the dedicated site views
(``/sites/{site_id}/consommations-pdl/...`` and ``/livraisons-pdl/...``).
"""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from app.enums.energy_type import EnergyTypeEnum
from app.enums.pdl_class import PDLClassEnum
from app.schemas.base import APIModel
from app.schemas.consommation_pdl import ConsommationMensuelleProrateeSchema
from app.schemas.livraison_pdl import LivraisonMensuelleProrateeSchema
from app.schemas.pdl_agregation import (
    ConsommationAgregationAnnuelleSchema,
    LivraisonAgregationAnnuelleSchema,
)
from app.schemas.pdl_site import PDLAffecteSiteBase


class PDLReseauConsommationsResponse(PDLAffecteSiteBase):
    """A network PDL attached to a site with its prorated monthly and annual consumptions."""

    energy_class: Literal[
        PDLClassEnum.electricite, PDLClassEnum.gaz_naturel, PDLClassEnum.rcu_rfu
    ] = Field(description="Classe du PDL (réseau) : discriminant de l'item")
    mensuelles: list[ConsommationMensuelleProrateeSchema] = Field(
        default_factory=list,
        description=(
            "Mois stockés, triés par année puis mois croissants, déjà proratisés "
            "(identique à GET /sites/{site_id}/consommations-pdl/mensuelles)"
        ),
    )
    annuelles: list[ConsommationAgregationAnnuelleSchema] = Field(
        default_factory=list,
        description=(
            "Années de 2021 (ou de la première année stockée) à l'année courante, "
            "quantités déjà proratisées (identique à "
            "GET /sites/{site_id}/consommations-pdl/annuelles)"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "energyClass": "electricite",
                    "unit": "kwh",
                    "tauxAffectation": 70.0,
                    "mensuelles": [
                        {
                            "annee": 2025,
                            "mois": 1,
                            "quantite": 864.19,
                            "quantiteKwh": 864.19,
                            "statut": "manuelle",
                        },
                        {
                            "annee": 2025,
                            "mois": 2,
                            "quantite": 875.0,
                            "quantiteKwh": 875.0,
                            "statut": "api",
                        },
                    ],
                    "annuelles": [
                        {
                            "annee": 2025,
                            "quantite": 1739.19,
                            "quantiteKwh": 1739.19,
                            "statut": "donnee_manquante",
                            "moisManquants": [3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
                            "moisEnConflit": [],
                        }
                    ],
                }
            ]
        }
    )


class PDLHorsReseauConsommationsResponse(PDLAffecteSiteBase):
    """An off-network PDL attached to a site with its prorated monthly and annual deliveries."""

    energy_class: Literal[PDLClassEnum.hors_reseau] = Field(
        description="Classe du PDL (hors réseau) : discriminant de l'item"
    )
    mensuelles: list[LivraisonMensuelleProrateeSchema] = Field(
        default_factory=list,
        description=(
            "Mois ayant au moins une livraison, triés par année puis mois "
            "croissants, quantités et coûts déjà proratisés (identique à "
            "GET /sites/{site_id}/livraisons-pdl/mensuelles)"
        ),
    )
    annuelles: list[LivraisonAgregationAnnuelleSchema] = Field(
        default_factory=list,
        description=(
            "Années de 2021 (ou de la première livraison) à l'année courante, "
            "quantités déjà proratisées (identique à "
            "GET /sites/{site_id}/livraisons-pdl/annuelles)"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "660e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "PDL_FIOUL_001",
                    "typeEnergie": "fioul_domestique",
                    "energyClass": "hors_reseau",
                    "unit": "litre",
                    "tauxAffectation": 100.0,
                    "mensuelles": [
                        {
                            "annee": 2025,
                            "mois": 3,
                            "quantite": 1600.0,
                            "quantiteKwh": 15952.0,
                            "cout": 2000.0,
                            "nombreLivraisons": 2,
                        }
                    ],
                    "annuelles": [
                        {
                            "annee": 2025,
                            "quantite": 1600.0,
                            "quantiteKwh": 15952.0,
                            "statut": "renseignee",
                            "nombreLivraisons": 2,
                        }
                    ],
                }
            ]
        }
    )


PDLConsommationsSiteResponse = Annotated[
    PDLReseauConsommationsResponse | PDLHorsReseauConsommationsResponse,
    Field(discriminator="energy_class"),
]


class TotalAnnuelParEnergieSchema(APIModel):
    """Share of one energy in the annual total of a site."""

    type_energie: EnergyTypeEnum = Field(description="Type d'énergie des PDL sommés")
    nombre_pdl: int = Field(
        ge=1,
        description="Nombre de PDL de cette énergie rattachés au site (y compris à 0 %)",
    )
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "Somme des quantiteKwh annuels (proratisés) des PDL de l'énergie ; "
            "null dès qu'un de ces PDL n'a pas de facteur de conversion"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "Somme des quantiteKwhAjustee annuels des PDL de l'énergie ; null dès "
            "qu'un de ces PDL n'en a pas (sans facteur de conversion ou sans "
            "facteur climatique sur l'année)"
        ),
    )


class SiteTotalAnnuelResponse(APIModel):
    """Annual total of a site across every energy, in kWh of final energy.

    Pure composition of the grouped view: the same PDLs, allocation rates and
    year window as ``GET /sites/{site_id}/consommations``.
    """

    annee: int = Field(description="Année du total")
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "Total toutes énergies en kWh d'énergie finale, somme des PDL "
            "convertibles ; null quand aucun PDL du site n'est convertible. "
            "`complet` dit si tous les PDL y sont"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "Total ajusté au climat, somme des quantiteKwhAjustee ; null dès qu'un "
            "PDL n'en a pas sur l'année (un total ajusté partiel n'aurait pas de sens)"
        ),
    )
    complet: bool = Field(
        description=(
            "false dès qu'un PDL du site n'a pas de facteur de conversion ou que son "
            "année est en donnee_manquante ou en conflit ; le total reste calculé "
            "sur ce qui est convertible"
        )
    )
    par_energie: list[TotalAnnuelParEnergieSchema] = Field(
        description="Détail par type d'énergie, dans l'ordre des énergies des PDL"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "annee": 2025,
                    "quantiteKwh": 184230.5,
                    "quantiteKwhAjustee": 191002.1,
                    "complet": False,
                    "parEnergie": [
                        {
                            "typeEnergie": "electricite",
                            "nombrePdl": 3,
                            "quantiteKwh": 120000.0,
                            "quantiteKwhAjustee": 124500.0,
                        },
                        {
                            "typeEnergie": "gaz_naturel",
                            "nombrePdl": 1,
                            "quantiteKwh": 54000.0,
                            "quantiteKwhAjustee": 56271.6,
                        },
                        {
                            "typeEnergie": "fioul_domestique",
                            "nombrePdl": 1,
                            "quantiteKwh": 10230.5,
                            "quantiteKwhAjustee": 10230.5,
                        },
                        {
                            "typeEnergie": "gaz_naturel_liquefie",
                            "nombrePdl": 1,
                            "quantiteKwh": None,
                            "quantiteKwhAjustee": None,
                        },
                    ],
                }
            ]
        }
    )
