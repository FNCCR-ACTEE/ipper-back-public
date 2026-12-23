"""Platform usage statistics over a period for the partner sub-API
(``GET /partner/v1/stats/activite``)."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import (
    Date,
    and_,
    cast,
    distinct,
    exists,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import (
    ACTION_CREATE,
    ACTION_IMPORT,
    ACTION_LOGIN,
    ACTION_STATUS_CHANGE,
    ACTION_UPDATE,
    ENTITY_ARMOIRE_ECLAIRAGE,
    ENTITY_CONSENTEMENT_COLLECTE,
    ENTITY_CONSOMMATION_EAU,
    ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
    ENTITY_CONSOMMATION_PDL,
    ENTITY_CONSOMMATION_VEHICULE,
    ENTITY_LIVRAISON_PDL,
    ENTITY_PDL,
    ENTITY_SITE,
    ENTITY_SITE_IMPORT,
)
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.origine_compte import OrigineCompteEnum
from app.enums.segment_op import SegmentOpEnum
from app.enums.segmenter_par import SegmenterParEnum
from app.models import (
    AuditActivity,
    DemandeAcces,
    DemandeCreationOp,
    OrganismePublic,
    User,
)
from app.schemas.stat_activite import (
    PartnerStatsActiviteResponse,
    StatsActionsEntiteActionSchema,
    StatsActionsJourSchema,
    StatsActionsOrganismeJourSchema,
    StatsActionsOrganismeSchema,
    StatsActionsSchema,
    StatsActionsSourceSchema,
    StatsActionsSourceUtilisateurSchema,
    StatsActionsUtilisateurSchema,
    StatsActiviteParams,
    StatsCohorteSchema,
    StatsCompteSchema,
    StatsComptesSchema,
    StatsConnexionsJourSchema,
    StatsConnexionsSchema,
    StatsConnexionsUtilisateurSchema,
    StatsJoursActionSchema,
    StatsJoursConnexionSchema,
    StatsPeriodeSchema,
    StatsRetentionSchema,
    StatsSerieCohortesSchema,
)
from app.services.stat import action_utilisateur, sans_role_global
from app.services.user import build_users_with_last_login_stmt
from app.utils.stat_periode import STATS_TIMEZONE, nombre_jours, periode_bounds
from app.utils.user import (
    organisme_principal,
    origine_compte,
    segment_op,
    user_display_name,
)


SANS_ACTION_JOURS = 90
TOP_UTILISATEURS_LIMIT = 50
# 26 weeks so that the 13 oldest cohorts always have an elapsed S+12 week.
NOMBRE_COHORTES = 26
# Week offsets after the creation week reported for each cohort.
SEMAINES_RETENTION = (1, 4, 12)
_PARIS = literal_column(f"'{STATS_TIMEZONE.key}'")


def heure_paris(column):
    """Wall-clock time in Europe/Paris of a timestamptz column."""
    return func.timezone(_PARIS, column)


def jour_paris(column):
    """Civil day (Europe/Paris) of a timestamptz column."""
    return cast(heure_paris(column), Date)


def semaine_paris(column):
    """Monday of the ISO week (Europe/Paris) of a timestamptz column."""
    return cast(func.date_trunc("week", heure_paris(column)), Date)


def _paris(moment: datetime | None) -> datetime | None:
    return moment.astimezone(STATS_TIMEZONE) if moment else None


async def _count(db: AsyncSession, query) -> int:
    return (await db.execute(query)).scalar() or 0


async def _comptes(
    db: AsyncSession, start: datetime, end: datetime
) -> StatsComptesSchema:
    depuis = end - timedelta(days=SANS_ACTION_JOURS)
    # A login is not an action: an account that only logged in is dormant.
    a_agi_recemment = exists().where(
        AuditActivity.user_id == User.id,
        action_utilisateur(),
        AuditActivity.created_at >= depuis,
        AuditActivity.created_at < end,
    )
    # Both persistent-counter figures come from one scan of ``users``.
    connexions = (
        await db.execute(
            select(
                func.count().filter(User.nombre_connexions == 0).label("jamais"),
                func.coalesce(func.sum(User.nombre_connexions), 0).label("cumul"),
            ).select_from(User)
        )
    ).one()
    return StatsComptesSchema(
        total=await _count(db, select(func.count(User.id))),
        actifs=await _count(
            db, select(func.count(User.id)).where(User.is_active.is_(True))
        ),
        crees_sur_periode=await _count(
            db,
            select(func.count(User.id)).where(
                User.created_at >= start, User.created_at < end
            ),
        ),
        # Accounts younger than the look-back window cannot be dormant yet.
        sans_action_90j=await _count(
            db,
            select(func.count(User.id)).where(
                User.created_at < depuis, ~a_agi_recemment
            ),
        ),
        jamais_connectes=connexions.jamais,
        connexions_cumulees=connexions.cumul,
        liste=await _liste_comptes(db, start, end),
    )


def op_de_rattachement(user: User) -> OrganismePublic | None:
    """Main OP of a user (rule in ``organisme_principal``, shared with the
    LOGIN audit event): None without any direct OP role."""
    directs = [
        role
        for role in user.roles
        if not role.is_inherited and role.organisme_public is not None
    ]
    op_id = organisme_principal(
        user.proconnect_siret,
        ((role.op_id, role.role, role.organisme_public.nom) for role in directs),
    )
    if op_id is None:
        return None
    return next(role.organisme_public for role in directs if role.op_id == op_id)


def champs_compte(
    user: User, op: OrganismePublic | None, derniere_connexion: datetime | None
) -> dict:
    """Fields shared by the login ranking and the account list."""
    return {
        "user_id": str(user.id),
        "nom": user_display_name(user),
        "op_id": op.id if op else None,
        "op_nom": op.nom if op else None,
        "nombre_connexions": user.nombre_connexions,
        "derniere_connexion": _paris(derniere_connexion),
        "actif": user.is_active,
    }


# Audit rows marking the onboarding milestones of an account (the actor is the
# account: ``audit_activity.user_id``).
JALON_SITE = or_(
    and_(
        AuditActivity.entity_type == ENTITY_SITE,
        AuditActivity.action.in_((ACTION_CREATE, ACTION_STATUS_CHANGE)),
    ),
    and_(
        AuditActivity.entity_type == ENTITY_SITE_IMPORT,
        AuditActivity.action == ACTION_IMPORT,
    ),
)
JALON_SAISIE = and_(
    AuditActivity.entity_type.in_(
        (
            ENTITY_PDL,
            ENTITY_CONSOMMATION_PDL,
            ENTITY_LIVRAISON_PDL,
            ENTITY_CONSOMMATION_EAU,
            ENTITY_CONSOMMATION_VEHICULE,
            ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
            ENTITY_ARMOIRE_ECLAIRAGE,
        )
    ),
    AuditActivity.action.in_((ACTION_CREATE, ACTION_UPDATE)),
)
JALON_MANDAT = and_(
    AuditActivity.entity_type == ENTITY_CONSENTEMENT_COLLECTE,
    AuditActivity.action == ACTION_CREATE,
)


async def _profils_comptes(
    db: AsyncSession, start: datetime, end: datetime
) -> list[tuple[User, datetime | None]]:
    """Accounts created in ``[start, end)`` with their roles (OP detail
    included) and last session, by creation date."""
    stmt, _ = build_users_with_last_login_stmt()
    rows = await db.execute(
        stmt.where(User.created_at >= start, User.created_at < end).order_by(
            User.created_at, User.id
        )
    )
    return list(rows.unique().all())


async def _traces_activation(
    db: AsyncSession, user_ids: list[UUID]
) -> tuple[set[UUID], set[UUID]]:
    """Accounts with an accepted OP creation request, and accounts with an
    accepted access request, among ``user_ids``."""
    if not user_ids:
        return set(), set()
    creations = await db.execute(
        select(DemandeCreationOp.requested_by_id).where(
            DemandeCreationOp.requested_by_id.in_(user_ids),
            DemandeCreationOp.status == DemandeCreationOpStatusEnum.accepted,
        )
    )
    demandes = await db.execute(
        select(DemandeAcces.user_id).where(
            DemandeAcces.user_id.in_(user_ids),
            DemandeAcces.status == DemandeAccesStatusEnum.accepted,
        )
    )
    return set(creations.scalars().all()), set(demandes.scalars().all())


def _segment(user: User) -> SegmentOpEnum:
    op = op_de_rattachement(user)
    return segment_op(op.type_op if op else None)


def _origine(
    user: User, creations: set[UUID], demandes: set[UUID]
) -> OrigineCompteEnum | None:
    return origine_compte(
        creation_op_acceptee=user.id in creations,
        demande_acceptee=user.id in demandes,
        siret=user.proconnect_siret,
        op_ids_directs=(
            role.op_id
            for role in user.roles
            if not role.is_inherited and role.organisme_public is not None
        ),
        is_active=user.is_active,
    )


async def _liste_comptes(
    db: AsyncSession, start: datetime, end: datetime
) -> list[StatsCompteSchema]:
    """One entry per account created over the period, with its segment, origin
    and the first audit row of each onboarding milestone."""
    profils = await _profils_comptes(db, start, end)
    user_ids = [user.id for user, _ in profils]
    if not user_ids:
        return []
    creations, demandes = await _traces_activation(db, user_ids)
    jalons_rows = await db.execute(
        select(
            AuditActivity.user_id,
            func.min(AuditActivity.created_at).filter(
                AuditActivity.action == ACTION_LOGIN
            ),
            func.min(AuditActivity.created_at).filter(JALON_SITE),
            func.min(AuditActivity.created_at).filter(JALON_SAISIE),
            func.min(AuditActivity.created_at).filter(JALON_MANDAT),
        )
        .where(AuditActivity.user_id.in_(user_ids))
        .group_by(AuditActivity.user_id)
    )
    jalons = {row[0]: row[1:] for row in jalons_rows.all()}

    liste = []
    for user, derniere_connexion in profils:
        op = op_de_rattachement(user)
        connexion, site, saisie, mandat = jalons.get(user.id, (None,) * 4)
        liste.append(
            StatsCompteSchema(
                **champs_compte(user, op, derniere_connexion),
                date_creation=_paris(user.created_at),
                segment=segment_op(op.type_op if op else None),
                origine=_origine(user, creations, demandes),
                premiere_connexion=_paris(connexion),
                premier_site=_paris(site),
                premiere_saisie=_paris(saisie),
                premier_mandat=_paris(mandat),
            )
        )
    return liste


async def _top_utilisateurs_par_connexions(
    db: AsyncSession,
) -> list[StatsConnexionsUtilisateurSchema]:
    """Top accounts by persistent login counter (zero counters excluded), with
    the last login derived exactly as in the users listing / export."""
    stmt, _ = build_users_with_last_login_stmt()
    rows = (
        await db.execute(
            stmt.where(User.nombre_connexions > 0)
            .order_by(User.nombre_connexions.desc(), User.id)
            .limit(TOP_UTILISATEURS_LIMIT)
        )
    ).all()
    return [
        StatsConnexionsUtilisateurSchema(
            **champs_compte(user, op_de_rattachement(user), derniere_connexion)
        )
        for user, derniere_connexion in rows
    ]


async def _nombre_connexions(db: AsyncSession, user_ids: list[UUID]) -> dict[UUID, int]:
    """Persistent login counter of each user, in one query (an account that no
    longer exists is simply absent)."""
    if not user_ids:
        return {}
    rows = await db.execute(
        select(User.id, User.nombre_connexions).where(User.id.in_(user_ids))
    )
    return dict(rows.all())


async def _connexions(
    db: AsyncSession, start: datetime, end: datetime, jours: list[date]
) -> StatsConnexionsSchema:
    dans_periode = (
        AuditActivity.action == ACTION_LOGIN,
        AuditActivity.created_at >= start,
        AuditActivity.created_at < end,
    )
    jour = jour_paris(AuditActivity.created_at)

    rows = await db.execute(
        select(jour, func.count(), func.count(distinct(AuditActivity.user_id)))
        .where(*dans_periode)
        .group_by(jour)
    )
    par_jour = {
        j: (nombre_connexions, nombre_utilisateurs)
        for j, nombre_connexions, nombre_utilisateurs in rows.all()
    }

    jours_par_utilisateur = (
        select(func.count(distinct(jour)).label("nombre_jours"))
        .where(*dans_periode)
        .group_by(AuditActivity.user_id)
        .subquery()
    )
    histogramme = await db.execute(
        select(jours_par_utilisateur.c.nombre_jours, func.count())
        .group_by(jours_par_utilisateur.c.nombre_jours)
        .order_by(jours_par_utilisateur.c.nombre_jours)
    )

    return StatsConnexionsSchema(
        total=sum(nombre_connexions for nombre_connexions, _ in par_jour.values()),
        utilisateurs_distincts=await _count(
            db,
            select(func.count(distinct(AuditActivity.user_id))).where(*dans_periode),
        ),
        par_jour=[
            StatsConnexionsJourSchema(
                date=j,
                nombre_connexions=par_jour.get(j, (0, 0))[0],
                nombre_utilisateurs=par_jour.get(j, (0, 0))[1],
            )
            for j in jours
        ],
        jours_de_connexion_par_utilisateur=[
            StatsJoursConnexionSchema(nombre_jours=n, nombre_utilisateurs=u)
            for n, u in histogramme.all()
        ],
        par_utilisateur=await _top_utilisateurs_par_connexions(db),
    )


async def _actions(
    db: AsyncSession,
    start: datetime,
    end: datetime,
    jours: list[date],
    *,
    inclure_administrateurs: bool,
) -> StatsActionsSchema:
    dans_periode = (AuditActivity.created_at >= start, AuditActivity.created_at < end)
    jour = jour_paris(AuditActivity.created_at)
    auteurs = (
        () if inclure_administrateurs else (sans_role_global(AuditActivity.user_id),)
    )

    def _select(*columns):
        """Select over user-initiated actions of the period (a login is
        audited on the user but is not an action)."""
        return select(*columns).where(action_utilisateur(), *dans_periode, *auteurs)

    rows = await db.execute(
        _select(jour, AuditActivity.entity_type, func.count()).group_by(
            jour, AuditActivity.entity_type
        )
    )
    par_jour_entite: dict[date, dict[str, int]] = defaultdict(dict)
    for j, entite, n in rows.all():
        par_jour_entite[j][entite] = n

    rows = await db.execute(
        _select(
            AuditActivity.entity_type,
            AuditActivity.action,
            func.count(),
            func.count(distinct(AuditActivity.request_id)),
        )
        .group_by(AuditActivity.entity_type, AuditActivity.action)
        .order_by(func.count().desc(), AuditActivity.entity_type, AuditActivity.action)
    )
    par_entite_et_action = [
        StatsActionsEntiteActionSchema(
            entity_type=entite, action=action, count=n, gestes=gestes
        )
        for entite, action, n, gestes in rows.all()
    ]

    jours_par_utilisateur = (
        _select(func.count(distinct(jour)).label("nombre_jours"))
        .group_by(AuditActivity.user_id)
        .subquery()
    )
    histogramme = await db.execute(
        select(jours_par_utilisateur.c.nombre_jours, func.count())
        .group_by(jours_par_utilisateur.c.nombre_jours)
        .order_by(jours_par_utilisateur.c.nombre_jours)
    )
    jours_actifs_par_utilisateur = [
        StatsJoursActionSchema(nombre_jours=n, nombre_utilisateurs=u)
        for n, u in histogramme.all()
    ]

    avec_op = AuditActivity.op_id.is_not(None)
    rows_op_entite = await db.execute(
        _select(AuditActivity.op_id, AuditActivity.entity_type, func.count())
        .where(avec_op)
        .group_by(AuditActivity.op_id, AuditActivity.entity_type)
    )
    par_entite_op: dict[str, dict[str, int]] = defaultdict(dict)
    for op_id, entite, n in rows_op_entite.all():
        par_entite_op[op_id][entite] = n

    # The per-day query also carries the OP name (live name, else the
    # denormalised one) and the last action timestamp, so no extra query is
    # needed for the per-OP header.
    rows_op_jour = await db.execute(
        _select(
            AuditActivity.op_id,
            jour,
            func.count(),
            func.max(AuditActivity.created_at),
            func.max(func.coalesce(OrganismePublic.nom, AuditActivity.op_name)),
        )
        .outerjoin(OrganismePublic, OrganismePublic.id == AuditActivity.op_id)
        .where(avec_op)
        .group_by(AuditActivity.op_id, jour)
        .order_by(jour)
    )
    par_jour_op: dict[str, list[StatsActionsOrganismeJourSchema]] = defaultdict(list)
    derniere_action_op: dict[str, datetime] = {}
    noms_op: dict[str, str] = {}
    for op_id, j, n, derniere_action, nom in rows_op_jour.all():
        par_jour_op[op_id].append(
            StatsActionsOrganismeJourSchema(date=j, nombre_actions=n)
        )
        derniere_action_op[op_id] = max(
            derniere_action_op.get(op_id, derniere_action), derniere_action
        )
        noms_op[op_id] = nom or op_id

    rows_utilisateur = (
        await db.execute(
            _select(
                AuditActivity.user_id,
                func.max(AuditActivity.user_name),
                AuditActivity.op_id,
                AuditActivity.source,
                func.count(),
            ).group_by(AuditActivity.user_id, AuditActivity.op_id, AuditActivity.source)
        )
    ).all()
    utilisateurs_op: dict[str, set[UUID]] = defaultdict(set)
    par_utilisateur_op: dict[tuple[UUID, str | None], int] = defaultdict(int)
    par_utilisateur_source: dict[UUID, dict[str | None, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    noms: dict[UUID, str | None] = {}
    for user_id, user_name, op_id, source, n in rows_utilisateur:
        if op_id is not None:
            utilisateurs_op[op_id].add(user_id)
        par_utilisateur_op[user_id, op_id] += n
        par_utilisateur_source[user_id][source] += n
        noms.setdefault(user_id, user_name)

    par_organisme = sorted(
        (
            StatsActionsOrganismeSchema(
                op_id=op_id,
                op_nom=noms_op[op_id],
                nombre_actions=sum(par_entite.values()),
                par_entite=par_entite,
                utilisateurs_distincts=len(utilisateurs_op[op_id]),
                jours_actifs=len(par_jour_op[op_id]),
                derniere_action=derniere_action_op[op_id].astimezone(STATS_TIMEZONE),
                par_jour=par_jour_op[op_id],
            )
            for op_id, par_entite in par_entite_op.items()
        ),
        key=lambda o: (-o.nombre_actions, o.op_id),
    )

    totaux: dict[UUID, int] = defaultdict(int)
    op_principal: dict[UUID, tuple[int, str]] = {}
    for (user_id, op_id), n in par_utilisateur_op.items():
        totaux[user_id] += n
        if op_id is not None and n > op_principal.get(user_id, (0, ""))[0]:
            op_principal[user_id] = (n, op_id)
    classement = sorted(totaux.items(), key=lambda kv: (-kv[1], str(kv[0])))
    top = classement[:TOP_UTILISATEURS_LIMIT]
    connexions = await _nombre_connexions(db, [user_id for user_id, _ in top])
    par_utilisateur = []
    for user_id, nombre_actions in top:
        op_id = op_principal.get(user_id, (0, None))[1]
        par_utilisateur.append(
            StatsActionsUtilisateurSchema(
                user_id=str(user_id),
                nom=noms.get(user_id),
                op_id=op_id,
                op_nom=noms_op.get(op_id) if op_id else None,
                nombre_actions=nombre_actions,
                nombre_connexions=connexions.get(user_id, 0),
                par_source=[
                    StatsActionsSourceUtilisateurSchema(source=source, nombre_actions=n)
                    for source, n in _par_nombre_decroissant(
                        par_utilisateur_source[user_id]
                    )
                ],
            )
        )

    actions_source: dict[str | None, int] = defaultdict(int)
    utilisateurs_source: dict[str | None, set[UUID]] = defaultdict(set)
    for user_id, sources in par_utilisateur_source.items():
        for source, n in sources.items():
            actions_source[source] += n
            utilisateurs_source[source].add(user_id)

    # total, contributeurs and organismes_actifs are derived from the rows
    # already fetched under the same filter; only the system count needs SQL.
    return StatsActionsSchema(
        total=sum(totaux.values()),
        systeme=await _count(
            db,
            select(func.count(AuditActivity.id)).where(
                AuditActivity.user_id.is_(None), *dans_periode
            ),
        ),
        utilisateurs_contributeurs=len(totaux),
        organismes_actifs=len(par_entite_op),
        par_jour=[
            StatsActionsJourSchema(date=j, par_entite=par_jour_entite.get(j, {}))
            for j in jours
        ],
        par_entite_et_action=par_entite_et_action,
        jours_actifs_par_utilisateur=jours_actifs_par_utilisateur,
        par_organisme=par_organisme,
        par_utilisateur=par_utilisateur,
        par_source=[
            StatsActionsSourceSchema(
                source=source,
                nombre_actions=n,
                utilisateurs_distincts=len(utilisateurs_source[source]),
            )
            for source, n in _par_nombre_decroissant(actions_source)
        ],
    )


def _par_nombre_decroissant(
    compteurs: dict[str | None, int],
) -> list[tuple[str | None, int]]:
    """Channel counters by decreasing count, ties on the channel (null last)."""
    return sorted(
        compteurs.items(), key=lambda kv: (-kv[1], kv[0] is None, kv[0] or "")
    )


def _semaines_cohortes(date_fin: date) -> list[date]:
    """Mondays of the cohort weeks, the last one being the week of date_fin."""
    lundi_fin = date_fin - timedelta(days=date_fin.weekday())
    return [
        lundi_fin - timedelta(weeks=NOMBRE_COHORTES - 1 - i)
        for i in range(NOMBRE_COHORTES)
    ]


def _cohortes(
    semaines: list[date],
    date_fin: date,
    semaine_creation: dict[UUID, date],
    semaines_actives: dict[UUID, set[date]],
    semaines_connexion: dict[UUID, set[date]],
) -> list[StatsCohorteSchema]:
    """Cohort table of the given accounts: a S+n cell is None while its week
    is not over at date_fin."""
    membres: dict[date, list[UUID]] = defaultdict(list)
    for user_id, semaine in semaine_creation.items():
        membres[semaine].append(user_id)

    def cellule(semaine: date, n: int, semaines_par_compte) -> int | None:
        cible = semaine + timedelta(weeks=n)
        if cible + timedelta(days=6) > date_fin:
            return None
        return sum(
            1 for user_id in membres[semaine] if cible in semaines_par_compte[user_id]
        )

    cohortes = []
    for semaine in semaines:
        cellules = {}
        for n in SEMAINES_RETENTION:
            cellules[f"actifs_s{n}"] = cellule(semaine, n, semaines_actives)
            cellules[f"revenus_s{n}"] = cellule(semaine, n, semaines_connexion)
        cohortes.append(
            StatsCohorteSchema(
                semaine=semaine, taille=len(membres[semaine]), **cellules
            )
        )
    return cohortes


async def _retention(
    db: AsyncSession, date_fin: date, segmenter_par: SegmenterParEnum | None
) -> StatsRetentionSchema:
    """Weekly cohorts of the accounts created over the NOMBRE_COHORTES weeks
    ending with the week of date_fin: an account is active in a week with at least one
    action (not a login), and came back in a week with at least one LOGIN."""
    semaines = _semaines_cohortes(date_fin)
    start, end = periode_bounds(semaines[0], date_fin)
    creation = semaine_paris(User.created_at)
    cohorte = (
        select(User.id.label("user_id"), creation.label("semaine"))
        .where(User.created_at >= start, User.created_at < end)
        .subquery()
    )
    semaine_creation: dict[UUID, date] = dict(
        (await db.execute(select(cohorte.c.user_id, cohorte.c.semaine))).all()
    )

    semaine = semaine_paris(AuditActivity.created_at)
    rows = await db.execute(
        select(
            AuditActivity.user_id,
            semaine,
            (AuditActivity.action == ACTION_LOGIN).label("connexion"),
        )
        .join(cohorte, cohorte.c.user_id == AuditActivity.user_id)
        .where(AuditActivity.created_at >= start, AuditActivity.created_at < end)
        .distinct()
    )
    semaines_actives: dict[UUID, set[date]] = defaultdict(set)
    semaines_connexion: dict[UUID, set[date]] = defaultdict(set)
    for user_id, s, connexion in rows.all():
        (semaines_connexion if connexion else semaines_actives)[user_id].add(s)

    def table(user_ids) -> list[StatsCohorteSchema]:
        return _cohortes(
            semaines,
            date_fin,
            {user_id: semaine_creation[user_id] for user_id in user_ids},
            semaines_actives,
            semaines_connexion,
        )

    series = []
    if segmenter_par is not None:
        profils = await _profils_comptes(db, start, end)
        if segmenter_par == SegmenterParEnum.segment:
            valeurs: list = list(SegmentOpEnum)
            valeur_de = {user.id: _segment(user) for user, _ in profils}
        else:
            creations, demandes = await _traces_activation(
                db, [user.id for user, _ in profils]
            )
            valeurs = [*OrigineCompteEnum, None]
            valeur_de = {
                user.id: _origine(user, creations, demandes) for user, _ in profils
            }
        series = [
            StatsSerieCohortesSchema(
                valeur=valeur.value if valeur is not None else None,
                cohortes=table(
                    user_id
                    for user_id in semaine_creation
                    if valeur_de.get(user_id) == valeur
                ),
            )
            for valeur in valeurs
        ]

    return StatsRetentionSchema(
        cohortes=table(semaine_creation),
        segmenter_par=segmenter_par,
        series=series,
    )


async def get_partner_stats_activite(
    db: AsyncSession, params: StatsActiviteParams
) -> PartnerStatsActiviteResponse:
    """Compute accounts, logins and user actions over the requested period."""
    date_debut, date_fin = params.periode
    start, end = periode_bounds(date_debut, date_fin)
    jours = [
        date_debut + timedelta(days=i)
        for i in range(nombre_jours(date_debut, date_fin))
    ]
    return PartnerStatsActiviteResponse(
        periode=StatsPeriodeSchema(
            date_debut=date_debut, date_fin=date_fin, nombre_jours=len(jours)
        ),
        comptes=await _comptes(db, start, end),
        connexions=await _connexions(db, start, end, jours),
        actions=await _actions(
            db,
            start,
            end,
            jours,
            inclure_administrateurs=params.inclure_administrateurs,
        ),
        retention=await _retention(db, date_fin, params.segmenter_par),
    )
