"""Schemas for site verification endpoint."""

from uuid import UUID

from pydantic import Field

from app.enums.emprise_intersection import EmpriseIntersectionEnum
from app.enums.site_avertissement import SiteAvertissementCodeEnum
from app.schemas.base import APIModel
from app.schemas.site import SiteDetailedResponse


class ChampManquantSchema(APIModel):
    """Represents a missing required field."""

    code: str = Field(..., description="Code du champ manquant")
    libelle: str = Field(..., description="Libellé du champ manquant")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "code": "adressePrincipaleId",
                    "libelle": "Adresse principale",
                }
            ]
        }
    }


class BatimentVerificationErrorSchema(APIModel):
    """Represents verification errors for a single building."""

    batiment_id: str = Field(..., description="ID du bâtiment")
    batiment_nom: str = Field(..., description="Nom du bâtiment")
    champs_manquants: list[ChampManquantSchema] = Field(
        ..., description="Liste des champs manquants"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "batimentId": "309e9473-5365-40a4-8234-01b19cd46a08",
                    "batimentNom": "Bâtiment A",
                    "champsManquants": [
                        {
                            "code": "usagePrincipal",
                            "libelle": "Usage principal du bâtiment",
                        },
                        {
                            "code": "adressePrincipaleId",
                            "libelle": "Adresse principale du bâtiment",
                        },
                        {
                            "code": "batimentRnbs",
                            "libelle": "Identifiant(s) RNB du bâtiment",
                        },
                        {
                            "code": "surfacePlancher",
                            "libelle": "Surface plancher du bâtiment",
                        },
                        {
                            "code": "estChauffeRefroidi",
                            "libelle": "Bâtiment chauffé ou refroidi",
                        },
                    ],
                }
            ]
        }
    }


class SiteVerificationErrorDetailSchema(APIModel):
    """Error detail for site verification failure."""

    site_champs_manquants: list[ChampManquantSchema] = Field(
        ...,
        description="Liste des champs manquants sur le site",
    )
    batiments: list[BatimentVerificationErrorSchema] = Field(
        ..., description="Liste des erreurs par bâtiment", default_factory=list
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "siteChampsManquants": [
                        {
                            "code": "adressePrincipaleId",
                            "libelle": "Adresse principale du site",
                        },
                        {
                            "code": "usagePrincipal",
                            "libelle": "Usage principal du site",
                        },
                    ],
                    "batiments": [],
                }
            ]
        }
    }


class SiteVerificationAvertissementResponse(APIModel):
    """Non-blocking warning raised by a successful verification."""

    code: SiteAvertissementCodeEnum
    batiment_id: UUID
    batiment_nom: str
    intersection: EmpriseIntersectionEnum


class SiteVerifierResponse(SiteDetailedResponse):
    """Verified site plus non-blocking warnings (e.g. batiment hors emprise)."""

    avertissements: list[SiteVerificationAvertissementResponse] = Field(
        default_factory=list,
        description="Avertissements non bloquants détectés lors de la vérification",
    )
