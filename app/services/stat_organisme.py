"""Per-organisme usage and data-completion figures for the partner sub-API
(``GET /partner/v1/stats/organismes``)."""

from datetime import datetime

from sqlalchemy import distinct, exists, func, or_, select, union_all
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_CREATE, ENTITY_PDL, ENTITY_SITE
from app.enums.couverture_organisme import CouvertureOrganismeEnum
from app.models import (
    PDL,
    AuditActivity,
    Batiment,
    ConsommationEau,
    ConsommationEclairagePublic,
    ConsommationPDL,
    ConsommationVehicule,
    LivraisonPDL,
    OrganismePublic,
    Site,
    User,
    UserRole,
)
from app.models.pdl import DistributionPDL
from app.schemas.stat_organisme import (
    PartnerStatsOrganismesResponse,
    StatsOrganismeSchema,
    StatsOrganismesParams,
)
from app.services.stat import (
    action_utilisateur,
    ops_avec_compte,
    ops_couverts,
    roles_directs,
    roles_herites_hors_global,
    sans_role_global,
)
from app.utils.stat_periode import STATS_TIMEZONE


# Windows of the "modified sites" counters, in months (cumulative).
MODIFIES_DEPUIS_MOIS = (3, 6, 12)


def _paris(horodatage: datetime | None) -> datetime | None:
    return horodatage.astimezone(STATS_TIMEZONE) if horodatage else None


def derniere_action_par_site():
    """Last user action per site: logged on the site itself, on one of its
    children (bâtiment, PDL link) or on a consumption of a PDL distributed to it
    (consumption rows hang off their PDL). The log is small next to ``site``.
    ``touche`` tells whether a user without an IPPER global role acted on it."""
    par_utilisateur = action_utilisateur()
    collectivite = sans_role_global(AuditActivity.user_id)
    evenements = union_all(
        select(AuditActivity.entity_id, AuditActivity.created_at, collectivite).where(
            par_utilisateur, AuditActivity.entity_type == ENTITY_SITE
        ),
        select(
            AuditActivity.parent_entity_id, AuditActivity.created_at, collectivite
        ).where(par_utilisateur, AuditActivity.parent_entity_type == ENTITY_SITE),
        select(DistributionPDL.site_id, AuditActivity.created_at, collectivite)
        .join(DistributionPDL, DistributionPDL.pdl_id == AuditActivity.parent_entity_id)
        .where(par_utilisateur, AuditActivity.parent_entity_type == ENTITY_PDL),
    ).subquery()
    site_id, horodatage, par_collectivite = evenements.c
    return (
        select(
            site_id.label("site_id"),
            func.max(horodatage).label("at"),
            func.bool_or(par_collectivite).label("touche"),
        )
        .group_by(site_id)
        .subquery()
    )


def _date_arrivee():
    """Arrival of the OP on the platform, from its direct-role accounts.

    An account holding direct roles on many OPs (team or support account) must
    not give them all its own creation date: an agent of the OP itself (its
    ProConnect SIRET starts with the OP's SIREN, as in the users export) wins,
    then any account that logged in, then any account (the field stays set).
    Global-role and never-connected accounts are left out of the first two."""
    collectivite = sans_role_global(User.id)
    connecte = User.nombre_connexions > 0
    agent = func.starts_with(
        func.coalesce(func.trim(User.proconnect_siret), ""), UserRole.op_id
    )
    return func.coalesce(
        func.min(User.created_at).filter(collectivite, connecte, agent),
        func.min(User.created_at).filter(collectivite, connecte),
        func.min(User.created_at),
    )


async def _par_op(db: AsyncSession, query) -> dict[str, tuple]:
    """Rows of a query grouped by OP, keyed on their first column."""
    return {op_id: tuple(rest) for op_id, *rest in (await db.execute(query)).all()}


async def _annees_par_op(db: AsyncSession, table, perimetre) -> dict[str, list[int]]:
    annees = await _par_op(
        db,
        select(
            table.op_id, func.array_agg(aggregate_order_by(table.annee, table.annee))
        )
        .where(table.op_id.in_(perimetre))
        .group_by(table.op_id),
    )
    return {op_id: list(valeurs) for op_id, (valeurs,) in annees.items()}


def _identites(roles):
    """OPs carrying ``roles``, with their accounts and arrival. Grouping on the
    primary key lets PostgreSQL return the OP's other columns."""
    return (
        select(
            OrganismePublic.id,
            OrganismePublic.nom,
            OrganismePublic.type_op,
            func.count(distinct(UserRole.user_id)).filter(sans_role_global(User.id)),
            _date_arrivee(),
        )
        .select_from(UserRole)
        .join(OrganismePublic, OrganismePublic.id == UserRole.op_id)
        .join(User, User.id == UserRole.user_id)
        .where(roles)
        .group_by(OrganismePublic.id)
        .order_by(OrganismePublic.id)
    )


async def get_partner_stats_organismes(
    db: AsyncSession, params: StatsOrganismesParams
) -> PartnerStatsOrganismesResponse:
    """One line per OP with a direct role (and, on request, per OP only reached
    through an inherited role): arrival, activity and data completion."""
    date_calcul = datetime.now(STATS_TIMEZONE)

    directes = (await db.execute(_identites(roles_directs()))).all()
    heritees = (await db.execute(_identites(roles_herites_hors_global()))).all()
    utilisateurs_herites = {ligne[0]: ligne[3] for ligne in heritees}
    identites = [(*ligne, CouvertureOrganismeEnum.directe) for ligne in directes]
    perimetre = ops_avec_compte()
    if params.inclure_herites:
        perimetre = ops_couverts()
        avec_compte = {ligne[0] for ligne in directes}
        identites += [
            (op_id, nom, type_op, 0, arrivee, CouvertureOrganismeEnum.heritee)
            for op_id, nom, type_op, _, arrivee in heritees
            if op_id not in avec_compte
        ]
        identites.sort(key=lambda ligne: ligne[0])

    creation_site = (
        AuditActivity.entity_type == ENTITY_SITE,
        AuditActivity.action == ACTION_CREATE,
    )
    actions = await _par_op(
        db,
        select(
            AuditActivity.op_id,
            func.min(AuditActivity.created_at),
            func.max(AuditActivity.created_at),
            func.min(AuditActivity.created_at).filter(*creation_site),
        )
        .where(
            action_utilisateur(),
            sans_role_global(AuditActivity.user_id),
            AuditActivity.op_id.in_(perimetre),
        )
        .group_by(AuditActivity.op_id),
    )

    # Only the sites of the listed OPs are read (site.op_id and
    # batiment.site_id are indexed): bulk-loaded sites of the other OPs are
    # dormant by construction and would weigh on every call. Each site's last
    # modification is computed once in the subquery, then bucketed per OP.
    derniere_action = derniere_action_par_site()
    derniere_modif_batiments = (
        select(func.max(Batiment.updated_at))
        .where(Batiment.site_id == Site.id)
        .correlate(Site)
        .scalar_subquery()
    )
    sites_ops = (
        select(
            Site.op_id,
            Site.est_incomplet,
            Site.est_verifie,
            exists().where(DistributionPDL.site_id == Site.id).label("avec_pdl"),
            # GREATEST ignores NULLs: a site without bâtiment or action keeps
            # its own date.
            func.greatest(
                Site.updated_at, derniere_modif_batiments, derniere_action.c.at
            ).label("derniere_modification"),
            # Unlike updated_at, not bumped by the data team's bulk loads.
            derniere_action.c.touche,
        )
        .outerjoin(derniere_action, derniere_action.c.site_id == Site.id)
        .where(Site.op_id.in_(perimetre))
        .subquery()
    )
    sites = await _par_op(
        db,
        select(
            sites_ops.c.op_id,
            func.count(),
            func.count().filter(sites_ops.c.est_incomplet.is_(False)),
            func.count().filter(sites_ops.c.est_verifie.is_(True)),
            func.count().filter(sites_ops.c.avec_pdl),
            *(
                func.count().filter(
                    sites_ops.c.derniere_modification
                    >= func.now() - func.make_interval(0, mois)
                )
                for mois in MODIFIES_DEPUIS_MOIS
            ),
            func.count().filter(sites_ops.c.touche),
        ).group_by(sites_ops.c.op_id),
    )

    # Network PDLs carry monthly consumptions, off-network ones deliveries and
    # water meters annual volumes: every counted PDL can hold data.
    a_une_donnee = or_(
        exists().where(ConsommationPDL.pdl_id == PDL.id),
        exists().where(LivraisonPDL.pdl_id == PDL.id),
        exists().where(ConsommationEau.pdl_id == PDL.id),
    )
    pdls = await _par_op(
        db,
        select(PDL.op_id, func.count(), func.count().filter(a_une_donnee))
        .where(PDL.op_id.in_(perimetre))
        .group_by(PDL.op_id),
    )

    vehicules = await _annees_par_op(db, ConsommationVehicule, perimetre)
    eclairage = await _annees_par_op(db, ConsommationEclairagePublic, perimetre)

    organismes = []
    for (
        op_id,
        op_nom,
        type_op,
        utilisateurs,
        premiere_connexion,
        couverture,
    ) in identites:
        premiere_action, derniere_action, premier_site = actions.get(
            op_id, (None, None, None)
        )
        (
            nb_sites,
            complets,
            verifies,
            avec_pdl,
            modifies_3,
            modifies_6,
            modifies_12,
            touches,
        ) = sites.get(op_id, (0,) * 8)
        nb_pdls, pdls_avec_conso = pdls.get(op_id, (0, 0))
        organismes.append(
            StatsOrganismeSchema(
                op_id=op_id,
                op_nom=op_nom,
                type_op=type_op,
                couverture=couverture,
                utilisateurs=utilisateurs,
                utilisateurs_herites=utilisateurs_herites.get(op_id, 0),
                premiere_connexion=_paris(premiere_connexion),
                premiere_action=_paris(premiere_action),
                derniere_action=_paris(derniere_action),
                premier_site_cree=_paris(premier_site),
                sites=nb_sites,
                sites_complets=complets,
                sites_verifies=verifies,
                sites_avec_pdl=avec_pdl,
                sites_modifies_3_mois=modifies_3,
                sites_modifies_6_mois=modifies_6,
                sites_modifies_12_mois=modifies_12,
                sites_touches_par_collectivite=touches,
                pdls=nb_pdls,
                pdls_avec_consommation=pdls_avec_conso,
                annees_consommation_vehicules=vehicules.get(op_id, []),
                annees_consommation_eclairage_public=eclairage.get(op_id, []),
            )
        )

    return PartnerStatsOrganismesResponse(
        date_calcul=date_calcul, organismes=organismes
    )
