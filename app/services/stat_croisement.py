"""Site and building counters per combination of criteria for the partner
sub-API (``GET /partner/v1/stats/croisements``)."""

from datetime import datetime

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.periodicite_consommation import PeriodiciteConsommationEnum
from app.models import (
    Batiment,
    ConsommationEau,
    ConsommationPDL,
    LivraisonPDL,
    OrganismePublic,
    Site,
)
from app.models.pdl import DistributionPDL
from app.schemas.stat_croisement import (
    PartnerStatsCroisementsResponse,
    StatsCroisementBatimentSchema,
    StatsCroisementSiteSchema,
)
from app.services.stat import ops_couverts, periode_construction
from app.services.stat_organisme import derniere_action_par_site
from app.utils.stat_periode import STATS_TIMEZONE


MOIS_DONNEE_MIN = 3


def _donnees_par_site():
    """Data of the PDLs attached to each site. A site without a PDL has no row.
    A yearly total is stored on ``mois = 1``: it is not a month of data. An
    off-network PDL has deliveries, not months: each one covers the time until
    the next, so its months run from its first delivery to its last. A water
    meter holds annual volumes: they make the site hold data, but they are not
    a monthly series either."""
    mois = (
        select(
            ConsommationPDL.pdl_id,
            func.count()
            .filter(
                ConsommationPDL.periodicite
                != PeriodiciteConsommationEnum.annuelle.value
            )
            .label("mois"),
        )
        .group_by(ConsommationPDL.pdl_id)
        .subquery()
    )
    eau = select(ConsommationEau.pdl_id).group_by(ConsommationEau.pdl_id).subquery()
    livraisons = (
        select(
            LivraisonPDL.pdl_id,
            (
                func.max(LivraisonPDL.date_livraison)
                >= func.min(LivraisonPDL.date_livraison)
                + func.make_interval(0, MOIS_DONNEE_MIN)
            ).label("trois_mois"),
        )
        .group_by(LivraisonPDL.pdl_id)
        .subquery()
    )
    return (
        select(
            DistributionPDL.site_id,
            func.bool_or(
                or_(
                    mois.c.pdl_id.is_not(None),
                    livraisons.c.pdl_id.is_not(None),
                    eau.c.pdl_id.is_not(None),
                )
            ).label("avec_donnee"),
            func.bool_or(
                or_(mois.c.mois >= MOIS_DONNEE_MIN, livraisons.c.trois_mois)
            ).label("avec_trois_mois_donnee"),
        )
        .outerjoin(mois, mois.c.pdl_id == DistributionPDL.pdl_id)
        .outerjoin(eau, eau.c.pdl_id == DistributionPDL.pdl_id)
        .outerjoin(livraisons, livraisons.c.pdl_id == DistributionPDL.pdl_id)
        .group_by(DistributionPDL.site_id)
        .subquery()
    )


async def _sites(db: AsyncSession, derniere_action) -> list[StatsCroisementSiteSchema]:
    donnees = _donnees_par_site()
    batiments = (
        select(Batiment.site_id, func.count().label("nombre"))
        .group_by(Batiment.site_id)
        .subquery()
    )
    # Every site is read, the dormant ones of the other OPs included: they land
    # in the op_id NULL lines. The labels are the fields of the schema.
    lignes = (
        select(
            case((Site.op_id.in_(ops_couverts()), Site.op_id)).label("op_id"),
            Site.est_incomplet.is_(False).label("complet"),
            (func.coalesce(batiments.c.nombre, 0) > 0).label("avec_batiment"),
            donnees.c.site_id.is_not(None).label("avec_pdl"),
            func.coalesce(donnees.c.avec_donnee, False).label("avec_donnee"),
            func.coalesce(donnees.c.avec_trois_mois_donnee, False).label(
                "avec_trois_mois_donnee"
            ),
            Site.est_verifie.label("verifie"),
            func.coalesce(derniere_action.c.touche, False).label("revu"),
            func.coalesce(batiments.c.nombre, 0).label("batiments"),
        )
        .outerjoin(batiments, batiments.c.site_id == Site.id)
        .outerjoin(donnees, donnees.c.site_id == Site.id)
        .outerjoin(derniere_action, derniere_action.c.site_id == Site.id)
        .subquery()
    )
    criteres = [colonne for colonne in lignes.c if colonne.name != "batiments"]
    rows = await db.execute(
        select(
            *criteres,
            func.count().label("sites"),
            func.sum(lignes.c.batiments).label("batiments"),
        )
        .group_by(*criteres)
        .order_by(*criteres)
    )
    return [StatsCroisementSiteSchema(**ligne) for ligne in rows.mappings()]


async def _batiments(
    db: AsyncSession, derniere_action
) -> list[StatsCroisementBatimentSchema]:
    # The labels are the fields of the schema.
    lignes = (
        select(
            Site.est_incomplet.is_(False).label("site_complet"),
            Site.est_verifie.label("site_verifie"),
            func.coalesce(derniere_action.c.touche, False).label("site_revu"),
            OrganismePublic.type_op,
            Batiment.usage_principal.label("usage"),
            Batiment.est_chauffe_refroidi.label("chauffe_refroidi"),
            Batiment.niveau_hpe,
            periode_construction().label("periode_construction"),
            Batiment.source_surface_plancher.label("source_surface"),
            Batiment.surface_plancher,
        )
        .select_from(Batiment)
        .join(Site, Site.id == Batiment.site_id)
        .join(OrganismePublic, OrganismePublic.id == Site.op_id)
        .outerjoin(derniere_action, derniere_action.c.site_id == Site.id)
        .subquery()
    )
    criteres = [colonne for colonne in lignes.c if colonne.name != "surface_plancher"]
    rows = await db.execute(
        select(
            *criteres,
            func.count().label("batiments"),
            func.count(lignes.c.surface_plancher).label("batiments_avec_surface"),
            func.coalesce(func.sum(lignes.c.surface_plancher), 0.0).label("surface_m2"),
        )
        .group_by(*criteres)
        .order_by(*criteres)
    )
    return [StatsCroisementBatimentSchema(**ligne) for ligne in rows.mappings()]


async def get_partner_stats_croisements(
    db: AsyncSession,
) -> PartnerStatsCroisementsResponse:
    """Counters per observed combination of criteria: sites per OP, buildings
    over the whole platform."""
    derniere_action = derniere_action_par_site()
    return PartnerStatsCroisementsResponse(
        date_calcul=datetime.now(STATS_TIMEZONE),
        sites=await _sites(db, derniere_action),
        batiments=await _batiments(db, derniere_action),
    )
