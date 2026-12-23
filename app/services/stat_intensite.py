"""Energy intensity per site usage for the partner sub-API
(``GET /partner/v1/stats/intensite``)."""

from datetime import datetime

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.pdl_class import PDLClassEnum
from app.models import PDL, Batiment, ConsommationPDL, Site
from app.models.pdl import DistributionPDL
from app.schemas.stat_intensite import (
    PartnerStatsIntensiteResponse,
    StatsIntensiteUsageSchema,
)
from app.services.consommation_pdl import CONSOMMATION_EFFECTIVE_SQL
from app.services.stat import NON_RENSEIGNE
from app.utils.stat_periode import STATS_TIMEZONE, today_paris


MOIS_PAR_AN = 12


async def get_partner_stats_intensite(
    db: AsyncSession,
) -> PartnerStatsIntensiteResponse:
    """kWh/m² quartiles per usage over the measurable sites of last year."""
    annee = today_paris().year - 1
    effective = CONSOMMATION_EFFECTIVE_SQL

    conso_pdl = (
        select(
            ConsommationPDL.pdl_id,
            func.sum(effective).label("kwh"),
            func.count().label("mois"),
        )
        .where(ConsommationPDL.annee == annee, effective.is_not(None))
        .group_by(ConsommationPDL.pdl_id)
        .subquery()
    )
    # A PDL's share of a site: the sum of its distribution rates on the site
    # (one row in site mode, one per bâtiment in bâtiment mode).
    part = (
        select(
            DistributionPDL.site_id,
            DistributionPDL.pdl_id,
            func.sum(DistributionPDL.percentage).label("taux"),
        )
        .group_by(DistributionPDL.site_id, DistributionPDL.pdl_id)
        .subquery()
    )
    conso_site = (
        select(
            part.c.site_id,
            func.sum(conso_pdl.c.kwh * part.c.taux / 100).label("kwh"),
            # bool_and ignores NULLs: a PDL without any consumption must
            # read as incomplete, hence the coalesce. A PDL not counted in
            # kWh (network gas in m3) has no kWh to sum: its site is left out.
            func.bool_and(
                and_(
                    PDL.energy_class != PDLClassEnum.hors_reseau,
                    PDL.unit == EnergyStorageUnitEnum.kwh.value,
                    func.coalesce(conso_pdl.c.mois, 0) == MOIS_PAR_AN,
                )
            ).label("complet"),
            func.bool_and(PDL.energy_class == PDLClassEnum.electricite).label(
                "tout_electrique"
            ),
        )
        .join(PDL, PDL.id == part.c.pdl_id)
        .outerjoin(conso_pdl, conso_pdl.c.pdl_id == part.c.pdl_id)
        # A water meter is neither an energy nor a monthly series: it never
        # makes a site incomplete and never breaks its all-electric reading.
        .where(PDL.energy_class != PDLClassEnum.eau)
        .group_by(part.c.site_id)
        .subquery()
    )
    # The surface must cover what the PDLs supply. surface_totale sums the
    # bâtiments with a known surface only: a site with missing surfaces is left
    # out, unless none is known and the declared site surface stands in (all
    # bâtiments missing). In bâtiments mode, every bâtiment must be supplied:
    # one PDL on one bâtiment of three is not the site's consumption.
    nb_batiments = (
        select(func.count(Batiment.id))
        .where(Batiment.site_id == Site.id)
        .correlate(Site)
        .scalar_subquery()
    )
    surface_complete = or_(
        func.coalesce(Site.surfaces_manquantes, 0) == 0,
        Site.surfaces_manquantes == nb_batiments,
    )
    desservi_en_mode_site = exists().where(
        DistributionPDL.site_id == Site.id, DistributionPDL.batiment_id.is_(None)
    )
    batiment_non_desservi = exists().where(
        Batiment.site_id == Site.id,
        ~exists().where(DistributionPDL.batiment_id == Batiment.id),
    )
    intensite = (conso_site.c.kwh / Site.surface_totale).label("intensite")
    mesurables = (
        select(
            Site.usage_principal.label("usage"),
            intensite,
            conso_site.c.tout_electrique,
        )
        .join(conso_site, conso_site.c.site_id == Site.id)
        .where(
            conso_site.c.complet.is_(True),
            Site.surface_totale > 0,
            surface_complete,
            or_(desservi_en_mode_site, ~batiment_non_desservi),
        )
        .subquery()
    )

    def quartile(q: float):
        return func.percentile_cont(q).within_group(mesurables.c.intensite)

    rows = (
        await db.execute(
            select(
                mesurables.c.usage,
                func.count(),
                func.count().filter(mesurables.c.tout_electrique.is_(True)),
                quartile(0.25),
                quartile(0.5),
                quartile(0.75),
            )
            .group_by(mesurables.c.usage)
            .order_by(func.count().desc(), mesurables.c.usage)
        )
    ).all()
    par_usage = [
        StatsIntensiteUsageSchema(
            usage=usage or NON_RENSEIGNE,
            sites=sites,
            sites_tout_electriques=tout_electriques,
            q1=round(float(q1), 1),
            mediane=round(float(mediane), 1),
            q3=round(float(q3), 1),
        )
        for usage, sites, tout_electriques, q1, mediane, q3 in rows
    ]
    return PartnerStatsIntensiteResponse(
        date_calcul=datetime.now(STATS_TIMEZONE),
        annee=annee,
        sites_mesurables=sum(u.sites for u in par_usage),
        par_usage=par_usage,
    )
