"""Pydantic schemas for the energy conversion referentiel.

``GET /pdls/facteurs-conversion-energie`` exposes the table of
``app/constants/energie.py`` (annexe I of the decree of 10 April 2020) so a
client can display « 1 L de fioul = 9,97 kWh » or convert a quantity itself
without duplicating the rates. Like ``GET /batiments/usages``, the list is
frozen on the back-end side.
"""

from pydantic import ConfigDict, Field

from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.schemas.base import APIModel
from app.schemas.pagination import ListResponse


class FacteurConversionEnergieResponse(APIModel):
    """One line of the table: the energy, the purchase unit and the kWh rate."""

    type_energie: EnergyTypeEnum = Field(description="Type d'énergie du PDL")
    unit: EnergyStorageUnitEnum = Field(
        description="Unité d'achat convertie (celle du PDL ou de la livraison)"
    )
    facteur: float = Field(
        gt=0,
        description=(
            "kWh d'énergie finale (PCI) pour une unité : quantiteKwh = quantite × "
            "facteur"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"typeEnergie": "fioul_domestique", "unit": "litre", "facteur": 9.97},
                {"typeEnergie": "gaz_naturel", "unit": "kwh", "facteur": 0.9},
            ]
        }
    )


class FacteursConversionEnergieResponse(ListResponse[FacteurConversionEnergieResponse]):
    """The whole table with the version of the decree it comes from."""

    version: str = Field(
        description=(
            "Version de l'annexe en vigueur (identifiant de la constante côté "
            "back) ; change à chaque nouvel arrêté"
        )
    )
    source: str = Field(
        description="Référence réglementaire de la table (texte et lien Légifrance)"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "version": "annexe-I-2024-02-01",
                    "source": (
                        "Arrêté du 10 avril 2020, annexe I, version en vigueur au "
                        "1er février 2024 — "
                        "https://www.legifrance.gouv.fr/loda/article_lc/LEGIARTI000048547886"
                    ),
                    "total": 2,
                    "items": [
                        {
                            "typeEnergie": "fioul_domestique",
                            "unit": "litre",
                            "facteur": 9.97,
                        },
                        {"typeEnergie": "gaz_naturel", "unit": "kwh", "facteur": 0.9},
                    ],
                }
            ]
        }
    )
