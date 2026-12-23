"""Schemas for the site parcelles impact preview (dry-run of a PATCH)."""

from uuid import UUID

from pydantic import Field

from app.enums.emprise_intersection import EmpriseIntersectionEnum
from app.enums.site_avertissement import SiteAvertissementCodeEnum
from app.schemas.base import APIModel
from app.schemas.geojson import MultiPolygon


class SiteParcellesImpactParams(APIModel):
    """Query parameters: the target parcelle list the PATCH would receive."""

    parcelles: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Liste cible des références cadastrales du site (paramètre répété), "
            "telle qu'elle serait envoyée au PATCH"
        ),
    )


class SiteParcellesImpactPdlResponse(APIModel):
    id: UUID
    pdl_identifier: str | None = None
    percentage: float = Field(description="Part du PDL portée par ce bâtiment")
    multi_site: bool = Field(
        description="Le PDL a des lignes de distribution sur d'autres sites"
    )


class SiteParcellesImpactBatimentResponse(APIModel):
    """A batiment that the previsional emprise no longer covers."""

    id: UUID
    nom: str
    intersection: EmpriseIntersectionEnum
    pdls: list[SiteParcellesImpactPdlResponse]


class SiteParcellesImpactAvertissementResponse(APIModel):
    code: SiteAvertissementCodeEnum
    reference_cadastrale: str
    site_ids: list[UUID] = Field(
        description="Autres sites du même organisme portant déjà cette référence"
    )


class SiteParcellesImpactResponse(APIModel):
    """Effects of replacing the site parcelles by the target list."""

    parcelles_retirees: list[str]
    parcelles_ajoutees: list[str]
    emprise_previsionnelle: MultiPolygon | None = Field(
        default=None, description="Union des parcelles de la liste cible"
    )
    batiments: list[SiteParcellesImpactBatimentResponse] = Field(
        description="Bâtiments qui ne seraient plus couverts par l'emprise prévisionnelle"
    )
    avertissements: list[SiteParcellesImpactAvertissementResponse]
