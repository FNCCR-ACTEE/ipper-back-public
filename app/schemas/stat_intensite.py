"""Schemas for the partner energy-intensity statistics endpoint
(``GET /partner/v1/stats/intensite``)."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import APIModel


class StatsIntensiteUsageSchema(APIModel):
    """Distribution of the yearly consumption per m² of the measurable sites of
    one usage."""

    usage: str = Field(description="site.usage_principal (NULL → non_renseigne)")
    sites: int = Field(description="Sites mesurables de cet usage")
    sites_tout_electriques: int = Field(
        description=(
            "Dont sites dont tous les PDL sont électriques : bâtiment tout "
            "électrique ou autre énergie absente d'IPPER, que l'API ne distingue pas"
        )
    )
    q1: float = Field(description="Premier quartile, kWh/m²/an")
    mediane: float = Field(description="Médiane, kWh/m²/an")
    q3: float = Field(description="Troisième quartile, kWh/m²/an")


class PartnerStatsIntensiteResponse(APIModel):
    """Energy intensity (final energy, all network energies) per site usage
    over the last complete calendar year. A site is measurable when its
    surface_totale is known and complete (no bâtiment without surface, unless
    none has one and the declared site surface stands in), when it is supplied
    as a whole (a site-mode PDL, or every bâtiment supplied) and when every PDL
    distributed to it is a network PDL with a retained consumption for each of
    the 12 months; its consumption is the sum of those PDLs' yearly
    consumptions weighted by their distribution rate on the site. No climate
    correction (DJU)."""

    date_calcul: datetime
    annee: int
    sites_mesurables: int
    par_usage: list[StatsIntensiteUsageSchema] = Field(
        description="Usages avec au moins un site mesurable, du plus fourni au moins fourni"
    )
