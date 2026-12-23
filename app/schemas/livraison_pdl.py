"""Pydantic schemas for LivraisonPDL (Delivery) API.

Provides schemas for creating, updating, and returning delivery data
for off-network PDLs.
"""

from datetime import date, datetime
from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.livraison_source import LivraisonSourceEnum
from app.schemas.ajustement_climatique import AjustementSchema
from app.schemas.base import APIModel
from app.schemas.pdl_agregation import LivraisonAgregationAnnuelleSchema
from app.schemas.pdl_kpi import KPIAnneeCouranteSchema, KPIDernierReleveSchema
from app.schemas.pdl_site import PDLAffecteSiteBase
from app.schemas.saisie_masse import SAISIE_MASSE_MAX_ITEMS


class LivraisonBase(APIModel):
    """Base fields shared between create and response schemas."""

    date_livraison: date = Field(description="Date de livraison")
    quantite_livree: float = Field(
        gt=0, description="Quantité livrée (doit être positive)"
    )
    cout: float | None = Field(
        default=None,
        gt=0,
        description="Coût en euros (optionnel, doit être positif si renseigné)",
    )
    stock_avant_livraison: float | None = Field(
        default=None, ge=0, description="Stock avant livraison (optionnel)"
    )


class LivraisonCreate(LivraisonBase):
    """Schema for creating a new delivery (POST).

    The unit can be:
    - Explicitly provided (must be valid for the PDL's energy type)
    - Omitted to inherit from the PDL's default unit
    """

    pdl_id: UUID = Field(description="ID du PDL hors réseau associé")
    unit: EnergyStorageUnitEnum | None = Field(
        default=None,
        description="Unité de mesure (hérite du PDL si non spécifiée)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "dateLivraison": "2025-01-15",
                    "quantiteLivree": 1000.0,
                    "unit": "litre",
                    "cout": 1250.50,
                    "stockAvantLivraison": 200.0,
                }
            ]
        }
    )


class LivraisonReplace(LivraisonBase):
    """Schema for full replacement of a delivery (PUT).

    All fields except id, timestamps and cost are required; omitting
    the cost clears it.
    """

    pdl_id: UUID = Field(description="ID du PDL hors réseau associé")
    unit: EnergyStorageUnitEnum = Field(description="Unité de mesure")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "dateLivraison": "2025-01-15",
                    "quantiteLivree": 1200.0,
                    "unit": "litre",
                    "cout": 1500.00,
                    "stockAvantLivraison": 150.0,
                }
            ]
        }
    )


class LivraisonUpdate(APIModel):
    """Schema for partial update of a delivery (PATCH).

    All fields are optional.
    """

    date_livraison: date | None = Field(default=None, description="Date de livraison")
    quantite_livree: float | None = Field(
        default=None, gt=0, description="Quantité livrée (doit être positive)"
    )
    unit: EnergyStorageUnitEnum | None = Field(
        default=None, description="Unité de mesure"
    )
    cout: float | None = Field(
        default=None, gt=0, description="Coût en euros (doit être positif)"
    )
    stock_avant_livraison: float | None = Field(
        default=None, ge=0, description="Stock avant livraison"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "quantiteLivree": 1100.0,
                    "cout": 1375.00,
                }
            ]
        }
    )


class LivraisonResponse(LivraisonBase):
    """Schema for returning a delivery in API responses."""

    id: UUID = Field(description="Identifiant unique de la livraison")
    pdl_id: UUID = Field(description="ID du PDL hors réseau associé")
    unit: str = Field(description="Unité de mesure")
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "Quantité livrée convertie en kWh d'énergie finale (annexe I de "
            "l'arrêté du 10 avril 2020), arrondie à 2 décimales ; null sans "
            "facteur de conversion pour l'énergie et l'unité de la ligne"
        ),
    )
    facteur_kwh: float | None = Field(
        default=None,
        description=(
            "Facteur de conversion appliqué pour l'énergie du PDL et l'unité de "
            "la ligne (9,97 pour un litre de fioul, 1 pour une saisie en kWh…) ; "
            "null sans facteur"
        ),
    )
    quantite_ajustee: float | None = Field(
        default=None,
        description=(
            "Quantité livrée × facteur d'ajustement climatique du site du PDL "
            "pour le mois de la livraison (null sans facteur). Une livraison est "
            "un achat daté : le facteur du mois amplifie les pics de livraison"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "quantiteKwh × facteur d'ajustement climatique du mois de la "
            "livraison : conversion puis ajustement, null sans l'un des deux "
            "facteurs"
        ),
    )
    ajustement: AjustementSchema | None = Field(
        default=None,
        description="Facteur appliqué et flags de la station, ou raison de l'absence",
    )
    source: LivraisonSourceEnum = Field(
        description="Source de la livraison (uniquement 'manuelle' pour l'instant)"
    )
    saisie_user_id: UUID | None = Field(
        default=None,
        description="ID de l'utilisateur ayant saisi la livraison (figé à la création)",
    )
    saisie_user_name: str | None = Field(
        default=None,
        description="Nom de l'utilisateur ayant saisi la livraison",
    )
    saisie_at: datetime | None = Field(
        default=None, description="Date de saisie de la livraison"
    )
    created_at: datetime = Field(description="Date de création")
    updated_at: datetime = Field(description="Date de dernière modification")

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "123e4567-e89b-12d3-a456-426614174000",
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "dateLivraison": "2025-01-15",
                    "quantiteLivree": 1000.0,
                    "unit": "litre",
                    "quantiteKwh": 9970.0,
                    "facteurKwh": 9.97,
                    "cout": 1250.50,
                    "stockAvantLivraison": 200.0,
                    "source": "manuelle",
                    "saisieUserId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    "saisieUserName": "Jean Dupont",
                    "saisieAt": "2025-01-15T10:30:00Z",
                    "createdAt": "2025-01-15T10:30:00Z",
                    "updatedAt": "2025-01-15T10:30:00Z",
                }
            ]
        },
    )


class LivraisonSaisieMasseItem(LivraisonBase):
    """One delivery of a bulk entry (the PDL is given once for the call)."""

    unit: EnergyStorageUnitEnum | None = Field(
        default=None,
        description="Unité de mesure (hérite du PDL si non spécifiée)",
    )


class LivraisonsSaisieMasseRequest(APIModel):
    """Bulk entry of the deliveries of one off-network PDL."""

    pdl_id: UUID = Field(description="ID du PDL hors réseau")
    items: list[LivraisonSaisieMasseItem] = Field(
        min_length=1,
        max_length=SAISIE_MASSE_MAX_ITEMS,
        description="Livraisons à saisir",
    )
    confirmer: bool = Field(
        default=False,
        description=(
            "Faux : simulation, rien n'est écrit. Vrai : crée les livraisons "
            "'a_creer' en une transaction, refusé si une livraison est invalide"
        ),
    )
    creer_doublons: bool = Field(
        default=False,
        description=(
            "Vrai : crée aussi les livraisons 'doublon_possible' (même date et "
            "même quantité qu'une autre), seulement si le membre a confirmé que "
            "ce sont des livraisons distinctes"
        ),
    )


class LivraisonPDLListParams(APIModel):
    """Query parameters for listing deliveries."""

    pdl_id: UUID = Field(description="ID du PDL pour filtrer les livraisons")
    page: int = Field(default=1, ge=1, description="Numéro de page")
    page_size: int = Field(
        default=50,
        ge=1,
        le=100,
        description="Nombre d'éléments par page (défaut: 50)",
    )


class BulkDeleteLivraisonPDLParams(APIModel):
    """Query parameters for bulk deleting deliveries."""

    pdl_id: UUID = Field(description="ID du PDL dont supprimer les livraisons")


class LivraisonKPIDernierReleveSchema(KPIDernierReleveSchema):
    """Latest delivery recorded for a PDL.

    Extends the shared latest-entry schema with the exact delivery date, which
    is meaningful for deliveries (recorded on a precise day, not a month).
    """

    date_livraison: date = Field(description="Date exacte de la dernière livraison")


class LivraisonPDLKPIResponse(APIModel):
    """Delivery KPIs for a PDL.

    All fields are null when the PDL has no delivery at all.
    """

    annee_courante: KPIAnneeCouranteSchema | None = Field(
        default=None,
        description="Totaux de la période courante (quantité, coût, unité, couverture)",
    )
    dernier_releve: LivraisonKPIDernierReleveSchema | None = Field(
        default=None,
        description="Dernière livraison saisie sur le PDL",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "anneeCourante": {
                        "quantite": 3000.0,
                        "cout": 3750.50,
                        "unite": "litre",
                        "couverture": {"du": "2026-01-01", "au": "2026-06-15"},
                    },
                    "dernierReleve": {
                        "annee": 2026,
                        "mois": 5,
                        "quantite": 1000.0,
                        "cout": 1250.50,
                        "libelle": "mai 2026",
                        "unite": "litre",
                        "dateLivraison": "2026-05-12",
                    },
                }
            ]
        }
    )


class LivraisonMensuelleProrateeSchema(APIModel):
    """Deliveries of one month of a PDL, prorated by its allocation rate to the site.

    ``stockAvantLivraison`` is deliberately not exposed: a tank level is a
    physical reading that has no meaning once summed or prorated.
    """

    annee: int = Field(description="Année des livraisons")
    mois: int = Field(ge=1, le=12, description="Mois des livraisons (1-12)")
    quantite: float = Field(
        description=(
            "Somme des quantités livrées du mois × taux d'affectation au site "
            "/ 100, arrondie à 2 décimales (dans l'unité du PDL)"
        )
    )
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "Somme des livraisons du mois converties une à une en kWh d'énergie "
            "finale sur l'unité de chaque ligne (annexe I de l'arrêté du 10 avril "
            "2020) × taux d'affectation / 100, arrondie une fois à 2 décimales ; "
            "null dès qu'une livraison du mois n'a pas de facteur"
        ),
    )
    quantite_ajustee: float | None = Field(
        default=None,
        description=(
            "quantite × facteur d'ajustement climatique du site pour ce mois "
            "(null sans facteur)"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "quantiteKwh × facteur d'ajustement climatique du mois : conversion "
            "puis ajustement, null sans l'un des deux facteurs"
        ),
    )
    ajustement: AjustementSchema | None = Field(
        default=None,
        description="Facteur appliqué et flags de la station, ou raison de l'absence",
    )
    cout: float | None = Field(
        default=None,
        description=(
            "Somme des coûts renseignés du mois en euros × taux d'affectation "
            "au site / 100, arrondie à 2 décimales (null si aucune livraison "
            "du mois n'a de coût)"
        ),
    )
    nombre_livraisons: int = Field(
        ge=1, description="Nombre de livraisons enregistrées sur le mois"
    )


class PDLLivraisonsMensuellesResponse(PDLAffecteSiteBase):
    """An off-network PDL attached to a site with its prorated monthly deliveries."""

    livraisons: list[LivraisonMensuelleProrateeSchema] = Field(
        default_factory=list,
        description=(
            "Mois ayant au moins une livraison, triés par année puis mois "
            "croissants, quantités et coûts déjà proratisés"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "PDL_FIOUL_001",
                    "typeEnergie": "fioul_domestique",
                    "unit": "litre",
                    "tauxAffectation": 70.0,
                    "livraisons": [
                        {
                            "annee": 2025,
                            "mois": 1,
                            "quantite": 700.0,
                            "quantiteKwh": 6979.0,
                            "cout": None,
                            "nombreLivraisons": 1,
                        },
                        {
                            "annee": 2025,
                            "mois": 3,
                            "quantite": 1120.0,
                            "quantiteKwh": 11166.4,
                            "cout": 1400.0,
                            "nombreLivraisons": 2,
                        },
                    ],
                }
            ]
        }
    )


class PDLLivraisonsAnnuellesResponse(PDLAffecteSiteBase):
    """An off-network PDL attached to a site with its prorated annual totals.

    ``agregations`` reuses the PDL-level annual schema: ``quantite`` is the
    year's delivered total multiplied by the allocation rate, while
    ``statut`` and ``nombreLivraisons`` describe the PDL itself and do not
    depend on the rate.
    """

    agregations: list[LivraisonAgregationAnnuelleSchema] = Field(
        default_factory=list,
        description=(
            "Années de 2021 (ou de la première livraison) à l'année courante, "
            "triées croissantes, quantités déjà proratisées"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "PDL_FIOUL_001",
                    "typeEnergie": "fioul_domestique",
                    "unit": "litre",
                    "tauxAffectation": 70.0,
                    "agregations": [
                        {
                            "annee": 2025,
                            "quantite": 1260.0,
                            "quantiteKwh": 12562.2,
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
                    ],
                }
            ]
        }
    )
