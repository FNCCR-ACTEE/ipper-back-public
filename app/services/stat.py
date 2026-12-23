"""Global platform statistics for the partner sub-API (``GET /partner/v1/stats``)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, case, distinct, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.constants.audit import ACTION_LOGIN
from app.enums.consommation_source import ConsommationSourceEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.models import (
    PDL,
    AuditActivity,
    Batiment,
    ConsommationPDL,
    OrganismePublic,
    SessionUser,
    Site,
    User,
    UserRole,
)
from app.models.batiment import BatimentRNB
from app.models.pdl import DistributionPDL
from app.models.site import SiteParcelle
from app.schemas.stat import (
    PartnerStatsResponse,
    StatsActiviteSchema,
    StatsClasseSurfaceSchema,
    StatsCompletionBatimentsSchema,
    StatsCompletionSitesSchema,
    StatsConsommationMoisSchema,
    StatsConsommationsAnneeSchema,
    StatsDiversSchema,
    StatsPeriodeConstructionSchema,
    StatsRepartitionEntrySchema,
    StatsSurfaceSourceSchema,
    StatsSurfaceUsageSchema,
    StatsTopSiteSchema,
    StatsTotalsSchema,
)
from app.services.consommation_pdl import CONSOMMATION_EFFECTIVE_SQL
from app.utils.stat_periode import today_paris


TOP_SITES_LIMIT = 10
NON_RENSEIGNE = "non_renseigne"
ACTIVITY_WINDOW = timedelta(days=7)

# Same bounds as the "Année de construction" filter of the IPPER map.
PERIODES_CONSTRUCTION = ("avant_1948", "1948_1970", "1971_2000", "apres_2000")
# Lower bound included; 1 000 m² is the décret tertiaire threshold.
CLASSES_SURFACE = ("moins_500", "500_1000", "1000_5000", "5000_plus")
CONSOMMATIONS_MOIS = 36


def _label(value) -> str:
    """Group-by key as a label: None → 'non_renseigne', bool → 'true'/'false'."""
    if value is None:
        return NON_RENSEIGNE
    if isinstance(value, bool):
        return str(value).lower()
    return str(getattr(value, "value", value))


def _to_repartition(rows) -> list[StatsRepartitionEntrySchema]:
    return [
        StatsRepartitionEntrySchema(label=_label(value), count=count)
        for value, count in rows
    ]


def _count_where(*conditions):
    """``count(*) FILTER (WHERE ...)`` so one scan serves several counters."""
    return func.count().filter(*conditions)


def _adresse_renseignee(model):
    """Same rule as the completeness check (site_verification): a normalised
    (BAN) address or a manual one. A raw import label whose BAN resolution
    failed does not count."""
    return or_(
        model.adresse_principale_id.is_not(None), model.adresse_manuelle.is_not(None)
    )


def _nom_renseigne(model):
    """``nom`` is NOT NULL but imports write ``""`` when the name is missing."""
    return func.trim(model.nom) != ""


async def _count(db: AsyncSession, query) -> int:
    return (await db.execute(query)).scalar() or 0


async def _repartition(db: AsyncSession, column) -> list[StatsRepartitionEntrySchema]:
    """Group-by count on ``column``, NULLs folded into a 'non_renseigne' bucket."""
    rows = (
        await db.execute(
            select(column, func.count())
            .group_by(column)
            .order_by(func.count().desc(), column)
        )
    ).all()
    return _to_repartition(rows)


def roles_directs():
    """Direct (non-inherited) roles: the only ones that represent an OP."""
    return UserRole.is_inherited.is_(False)


def ops_avec_compte():
    """OPs carrying a direct role (global roles have no op_id and match nothing)."""
    return select(UserRole.op_id).where(roles_directs())


def action_utilisateur():
    """An action initiated by a user: carried by an account (system rows have
    no user) and not a login, which is audited on the user but is not an
    action. Every counter reading ``audit_activity`` as actions uses it."""
    return and_(
        AuditActivity.user_id.is_not(None), AuditActivity.action != ACTION_LOGIN
    )


def sans_role_global(user_id):
    """The account ``user_id`` holds no global role (the one with no op_id): IPPER
    administrators and editors act on behalf of OPs, they are not their users."""
    role_global = aliased(UserRole)
    return ~exists().where(role_global.user_id == user_id, role_global.op_id.is_(None))


def roles_herites_hors_global():
    """Inherited roles of accounts without an IPPER global role: the OP is worked
    on through its grouping, by someone who is not IPPER staff."""
    return and_(UserRole.is_inherited.is_(True), sans_role_global(UserRole.user_id))


def ops_couverts():
    """OPs with an account, plus those only reached through an inherited role."""
    return select(UserRole.op_id).where(
        or_(roles_directs(), roles_herites_hors_global())
    )


async def _repartition_roles_directs_par_type_op(
    db: AsyncSession, compte
) -> list[StatsRepartitionEntrySchema]:
    """Distinct ``compte`` values (``UserRole.user_id`` or ``UserRole.op_id``)
    per ``type_op`` of the OPs carrying a direct role, most populated first."""
    nb = func.count(distinct(compte))
    rows = (
        await db.execute(
            select(OrganismePublic.type_op, nb)
            .select_from(UserRole)
            .join(OrganismePublic, OrganismePublic.id == UserRole.op_id)
            .where(roles_directs())
            .group_by(OrganismePublic.type_op)
            .order_by(nb.desc(), OrganismePublic.type_op)
        )
    ).all()
    return _to_repartition(rows)


def _somme(column):
    return func.coalesce(func.sum(column), 0.0)


async def _par_tranche(
    db: AsyncSession, tranche, surface, labels: tuple[str, ...]
) -> list[tuple[str, int, float]]:
    """Row count and summed ``surface`` per ``tranche`` label, every label of
    ``labels`` then 'non_renseigne' listed in that order (empty ones at 0)."""
    rows = (
        await db.execute(
            select(tranche, func.count(), _somme(surface)).group_by(tranche)
        )
    ).all()
    par_tranche = {label: (nombre, float(total)) for label, nombre, total in rows}
    return [
        (label, *par_tranche.get(label, (0, 0.0))) for label in (*labels, NON_RENSEIGNE)
    ]


def periode_construction():
    """Label of the construction period of a ``Batiment``."""
    annee = Batiment.annee_construction
    return case(
        (annee.is_(None), NON_RENSEIGNE),
        (annee <= 1947, PERIODES_CONSTRUCTION[0]),
        (annee <= 1970, PERIODES_CONSTRUCTION[1]),
        (annee <= 2000, PERIODES_CONSTRUCTION[2]),
        else_=PERIODES_CONSTRUCTION[3],
    )


async def _periodes_construction(
    db: AsyncSession,
) -> list[StatsPeriodeConstructionSchema]:
    return [
        StatsPeriodeConstructionSchema(periode=label, batiments=nombre, surface_m2=m2)
        for label, nombre, m2 in await _par_tranche(
            db, periode_construction(), Batiment.surface_plancher, PERIODES_CONSTRUCTION
        )
    ]


async def _surfaces_par_usage(db: AsyncSession) -> list[StatsSurfaceUsageSchema]:
    surface = _somme(Batiment.surface_plancher)
    rows = (
        await db.execute(
            select(
                Batiment.usage_principal,
                func.count(),
                func.count(Batiment.surface_plancher),
                surface,
            )
            .group_by(Batiment.usage_principal)
            .order_by(surface.desc(), Batiment.usage_principal)
        )
    ).all()
    return [
        StatsSurfaceUsageSchema(
            usage=_label(usage),
            batiments=batiments,
            batiments_avec_surface=avec_surface,
            surface_m2=float(surface_m2),
        )
        for usage, batiments, avec_surface, surface_m2 in rows
    ]


async def _sites_par_classe_surface(db: AsyncSession) -> list[StatsClasseSurfaceSchema]:
    surface = Site.surface_totale
    classe = case(
        (or_(surface.is_(None), surface <= 0), NON_RENSEIGNE),
        (surface < 500, CLASSES_SURFACE[0]),
        (surface < 1000, CLASSES_SURFACE[1]),
        (surface < 5000, CLASSES_SURFACE[2]),
        else_=CLASSES_SURFACE[3],
    )
    return [
        StatsClasseSurfaceSchema(classe=label, sites=nombre, surface_m2=m2)
        for label, nombre, m2 in await _par_tranche(
            db, classe, surface, CLASSES_SURFACE
        )
    ]


async def _surfaces_par_source(db: AsyncSession) -> list[StatsSurfaceSourceSchema]:
    source = func.coalesce(Batiment.source_surface_plancher, NON_RENSEIGNE)
    surface = _somme(Batiment.surface_plancher)
    rows = (
        await db.execute(
            select(source, func.count(), surface)
            .where(Batiment.surface_plancher.is_not(None))
            .group_by(source)
            .order_by(surface.desc(), source)
        )
    ).all()
    return [
        StatsSurfaceSourceSchema(
            source=label, batiments=batiments, surface_m2=float(surface_m2)
        )
        for label, batiments, surface_m2 in rows
    ]


# Consumptions are stored in the PDL's unit and summed here as kWh: a PDL
# counted in another unit (network gas in m3, no kWh rate before IS-2037) is
# left out.
_EN_KWH = PDL.unit == EnergyStorageUnitEnum.kwh.value


async def _consommations_annee(db: AsyncSession) -> StatsConsommationsAnneeSchema:
    annee = today_paris().year
    effective = CONSOMMATION_EFFECTIVE_SQL
    kwh, pdls = (
        await db.execute(
            select(
                _somme(effective),
                func.count(distinct(ConsommationPDL.pdl_id)),
            )
            .join(PDL, PDL.id == ConsommationPDL.pdl_id)
            .where(ConsommationPDL.annee == annee, effective.is_not(None), _EN_KWH)
        )
    ).one()
    return StatsConsommationsAnneeSchema(
        annee=annee, kwh_total=float(kwh), pdls_avec_consommation=pdls
    )


async def _consommations_par_mois(
    db: AsyncSession,
) -> list[StatsConsommationMoisSchema]:
    """Last ``CONSOMMATIONS_MOIS`` complete calendar months, per energy."""
    today = today_paris()
    fin = today.year * 12 + today.month - 1  # current month, excluded
    debut = fin - CONSOMMATIONS_MOIS
    rang = ConsommationPDL.annee * 12 + ConsommationPDL.mois - 1
    # Mirror of CONSOMMATION_EFFECTIVE_SQL: the retained value is the API one
    # when selected, or by default when no manual value exists.
    telereleve = or_(
        ConsommationPDL.source_retenue == ConsommationSourceEnum.api.value,
        and_(
            ConsommationPDL.source_retenue.is_(None),
            ConsommationPDL.consommation.is_(None),
        ),
    )
    effective = CONSOMMATION_EFFECTIVE_SQL
    rows = (
        await db.execute(
            select(
                ConsommationPDL.annee,
                ConsommationPDL.mois,
                PDL.type_energie,
                func.sum(effective),
                func.coalesce(func.sum(effective).filter(telereleve), 0.0),
                func.count(distinct(ConsommationPDL.pdl_id)),
            )
            .join(PDL, PDL.id == ConsommationPDL.pdl_id)
            .where(rang >= debut, rang < fin, effective.is_not(None), _EN_KWH)
            .group_by(ConsommationPDL.annee, ConsommationPDL.mois, PDL.type_energie)
            .order_by(ConsommationPDL.annee, ConsommationPDL.mois, PDL.type_energie)
        )
    ).all()
    return [
        StatsConsommationMoisSchema(
            mois=f"{annee:04d}-{mois:02d}",
            energie=_label(energie),
            kwh=float(kwh),
            kwh_telereleves=float(telereleves),
            pdls=pdls,
        )
        for annee, mois, energie, kwh, telereleves, pdls in rows
    ]


async def get_partner_stats(db: AsyncSession) -> PartnerStatsResponse:
    """Compute the global statistics payload served to partner reporting tools."""
    # One scan per table: every scalar counter of that table is a FILTER
    # aggregate of the same SELECT.
    batiments = (
        await db.execute(
            select(
                func.count().label("total"),
                _count_where(_adresse_renseignee(Batiment)).label("adresse"),
                _count_where(_nom_renseigne(Batiment)).label("nom"),
                _count_where(Batiment.usage_principal.is_not(None)).label(
                    "usage_principal"
                ),
                _count_where(Batiment.annee_construction.is_not(None)).label(
                    "annee_construction"
                ),
                _count_where(Batiment.surface_plancher.is_not(None)).label(
                    "surface_plancher"
                ),
                _count_where(Batiment.est_chauffe_refroidi.is_(True)).label(
                    "chauffes_refroidis"
                ),
                _count_where(
                    Batiment.niveau_hpe.is_not(None),
                    Batiment.niveau_hpe != NON_RENSEIGNE,
                ).label("niveau_hpe_renseigne"),
                func.coalesce(func.sum(Batiment.surface_plancher), 0.0).label(
                    "surface_plancher_totale"
                ),
            ).select_from(Batiment)
        )
    ).one()

    sites = (
        await db.execute(
            select(
                func.count().label("total"),
                _count_where(_adresse_renseignee(Site)).label("adresse"),
                _count_where(_nom_renseigne(Site)).label("nom"),
                _count_where(Site.usage_principal.is_not(None)).label(
                    "usage_principal"
                ),
                _count_where(Site.est_verifie.is_(True)).label("verifies"),
                _count_where(Site.est_incomplet.is_(False)).label("complets"),
                _count_where(exists().where(DistributionPDL.site_id == Site.id)).label(
                    "avec_pdl"
                ),
                func.coalesce(func.sum(Site.surface_totale), 0.0).label(
                    "surface_totale"
                ),
            ).select_from(Site)
        )
    ).one()

    utilisateurs = (
        await db.execute(
            select(
                func.count().label("total"),
                _count_where(User.is_active.is_(True)).label("actifs"),
            ).select_from(User)
        )
    ).one()

    parcelles = (
        await db.execute(
            select(
                func.count().label("total"),
                func.count(distinct(SiteParcelle.reference_cadastrale)).label(
                    "distinctes"
                ),
            ).select_from(SiteParcelle)
        )
    ).one()

    totals = StatsTotalsSchema(
        organismes_publics=await _count(db, select(func.count(OrganismePublic.id))),
        organismes_avec_compte=await _count(
            db, select(func.count(distinct(UserRole.op_id))).where(roles_directs())
        ),
        sites=sites.total,
        batiments=batiments.total,
        batiments_avec_rnb=await _count(
            db, select(func.count(distinct(BatimentRNB.batiment_id)))
        ),
        surface_plancher_totale=float(sites.surface_totale),
        surface_plancher_batiments=float(batiments.surface_plancher_totale),
        pdls=await _count(db, select(func.count(PDL.id))),
        utilisateurs_actifs=utilisateurs.actifs,
        utilisateurs_total=utilisateurs.total,
    )

    completion_batiments = StatsCompletionBatimentsSchema(
        total=batiments.total,
        adresse=batiments.adresse,
        nom=batiments.nom,
        usage_principal=batiments.usage_principal,
        annee_construction=batiments.annee_construction,
        surface_plancher=batiments.surface_plancher,
    )

    completion_sites = StatsCompletionSitesSchema(
        total=sites.total,
        adresse=sites.adresse,
        nom=sites.nom,
        usage_principal=sites.usage_principal,
        verifies=sites.verifies,
        complets=sites.complets,
        avec_pdl=sites.avec_pdl,
    )

    divers = StatsDiversSchema(
        parcelles=parcelles.total,
        parcelles_distinctes=parcelles.distinctes,
        batiments_chauffes_refroidis=batiments.chauffes_refroidis,
        batiments_niveau_hpe_renseigne=batiments.niveau_hpe_renseigne,
    )

    since = datetime.now(UTC) - ACTIVITY_WINDOW
    activite = StatsActiviteSchema(
        utilisateurs_actifs_7j=await _count(
            db,
            select(func.count(distinct(SessionUser.user_id))).where(
                SessionUser.issued_at >= since
            ),
        ),
        interactions_7j=await _count(
            db,
            select(func.count(AuditActivity.id)).where(
                action_utilisateur(), AuditActivity.created_at >= since
            ),
        ),
    )

    top_rows = (
        await db.execute(
            select(
                Site.id,
                Site.nom,
                Site.op_id,
                OrganismePublic.nom,
                func.count(Batiment.id),
                Site.surface_totale,
            )
            .join(OrganismePublic, OrganismePublic.id == Site.op_id)
            .outerjoin(Batiment, Batiment.site_id == Site.id)
            .where(Site.surface_totale.is_not(None))
            .group_by(
                Site.id, Site.nom, Site.op_id, OrganismePublic.nom, Site.surface_totale
            )
            .order_by(Site.surface_totale.desc())
            .limit(TOP_SITES_LIMIT)
        )
    ).all()

    return PartnerStatsResponse(
        totals=totals,
        repartition_op_par_type=await _repartition(db, OrganismePublic.type_op),
        repartition_usages_batiments=await _repartition(db, Batiment.usage_principal),
        repartition_pdl_par_energie=await _repartition(db, PDL.type_energie),
        repartition_batiments_niveau_hpe=await _repartition(db, Batiment.niveau_hpe),
        repartition_batiments_chauffe_refroidi=await _repartition(
            db, Batiment.est_chauffe_refroidi
        ),
        repartition_utilisateurs_par_type_op=(
            await _repartition_roles_directs_par_type_op(db, UserRole.user_id)
        ),
        repartition_organismes_avec_compte_par_type=(
            await _repartition_roles_directs_par_type_op(db, UserRole.op_id)
        ),
        completion_batiments=completion_batiments,
        completion_sites=completion_sites,
        divers=divers,
        activite=activite,
        top_sites_par_surface=[
            StatsTopSiteSchema(
                site_id=str(site_id),
                nom=nom,
                op_id=op_id,
                op_nom=op_nom,
                nombre_batiments=nombre_batiments,
                surface_totale=float(surface_totale),
            )
            for site_id, nom, op_id, op_nom, nombre_batiments, surface_totale in top_rows
        ],
        batiments_par_periode_construction=await _periodes_construction(db),
        surfaces_par_usage=await _surfaces_par_usage(db),
        sites_par_classe_surface=await _sites_par_classe_surface(db),
        surfaces_par_source=await _surfaces_par_source(db),
        consommations_annee=await _consommations_annee(db),
        consommations_par_mois=await _consommations_par_mois(db),
    )
