"""Shared Pydantic schemas for the site-level PDL views.

The site views of consumptions (network PDLs) and deliveries (off-network
PDLs) list every PDL attached to a site with its allocation rate; this module
carries that common header so each view only adds its own values.
"""

from uuid import UUID

from pydantic import Field

from app.enums.energy_type import EnergyTypeEnum
from app.schemas.base import APIModel


class PDLAffecteSiteBase(APIModel):
    """Header of a PDL attached to a site (shared by the site views).

    Carries the PDL identity and its allocation rate to the site; each
    site-level view (monthly / annual consumptions, deliveries) completes it
    with its own values.
    """

    pdl_id: UUID = Field(description="Identifiant interne du PDL")
    pdl_identifier: str = Field(description="Identifiant métier du PDL (PRM, PCE...)")
    type_energie: EnergyTypeEnum = Field(description="Type d'énergie du PDL")
    unit: str = Field(description="Unité de mesure du PDL (ex : 'kwh', 'litre')")
    taux_affectation: float = Field(
        ge=0,
        le=100,
        description=(
            "Taux d'affectation du PDL au site en % (somme des lignes de "
            "distribution du PDL sur ce site, mode sites ou bâtiments)"
        ),
    )
