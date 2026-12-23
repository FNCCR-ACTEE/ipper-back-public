"""Schemas for the carto (vector tiles) endpoints."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.enums.energy_type import EnergyTypeEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.schemas.base import APIModel


class CartoTileParams(APIModel):
    """Query parameters for the vector tile endpoint"""

    op_id: str = Field(
        ...,
        description=(
            "SIREN of the organisme public whose features are returned. "
            "The current user must have read access to it."
        ),
    )


class SitePointPropertiesResponse(APIModel):
    """Feature properties exposed per site point (map clustering popups)."""

    id: str
    nom: str
    usage_principal: str | None = None
    surface_totale: float | None = None
    est_verifie: bool


class SitePointFeatureResponse(APIModel):
    """A single GeoJSON Point feature for a site."""

    type: Literal["Feature"] = "Feature"
    # GeoJSON Point geometry as produced by PostGIS ST_AsGeoJSON.
    geometry: dict[str, Any]
    properties: SitePointPropertiesResponse


class SitePointsCollectionResponse(APIModel):
    """GeoJSON FeatureCollection of site points for one organisation.

    Documentation-only response model: the handler returns the raw dict
    assembled by PostGIS to avoid re-serialising already RFC 7946 shaped JSON.
    """

    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[SitePointFeatureResponse]


class SiteSearchParams(APIModel):
    """Query parameters for the site autocomplete of the map search box."""

    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2)] = Field(
        ...,
        description=(
            "Texte recherché (2 caractères minimum). Chaque mot saisi doit "
            "correspondre au début d'un mot du nom ou de l'adresse principale "
            "du site (accents et casse ignorés, mots de liaison ignorés), ou "
            "au début du numéro d'un PDL rattaché au site (espaces ignorés). "
            "Une saisie sans lettre ni chiffre renvoie une liste vide."
        ),
    )
    op_id: str = Field(
        ...,
        description=(
            "SIREN of the organisme public whose sites are searched. "
            "The current user must have read access to it."
        ),
    )
    usages: list[UsageBatimentEnum] | None = Field(
        default=None,
        description="Filtre carte actif : usages principaux des sites (un ou plusieurs)",
    )
    types_energie: list[EnergyTypeEnum] | None = Field(
        default=None,
        description=(
            "Filtre carte actif : seuls les sites ayant au moins un PDL rattaché "
            "d'un de ces types d'énergie sont renvoyés"
        ),
    )
    surface_min: float | None = Field(
        default=None,
        ge=0,
        description="Filtre carte actif : surface plancher totale minimale (m²)",
    )
    surface_max: float | None = Field(
        default=None,
        ge=0,
        description="Filtre carte actif : surface plancher totale maximale (m²)",
    )


class SiteListItemResponse(APIModel):
    """One site of an organisation, as listed by name (no search text)."""

    id: UUID
    nom: str
    adresse: str | None = Field(
        default=None,
        description="Adresse principale du site, formatée pour l'affichage",
    )
    usage_principal: str | None = None


class SiteSearchItemResponse(SiteListItemResponse):
    """One site returned by the map search autocomplete."""

    matched_field: Literal["nom", "adresse", "pdl"] = Field(
        ...,
        description="Champ sur lequel le site a été trouvé (sa meilleure correspondance)",
    )
