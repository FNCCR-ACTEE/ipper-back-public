"""Schemas for the partner usage statistics endpoint
(``GET /partner/v1/stats/activite``)."""

from datetime import date, datetime

from pydantic import Field, PrivateAttr, model_validator

from app.enums.origine_compte import OrigineCompteEnum
from app.enums.segment_op import SegmentOpEnum
from app.enums.segmenter_par import SegmenterParEnum
from app.schemas.base import APIModel
from app.utils.stat_periode import (
    DEFAULT_PERIODE_JOURS,
    MAX_PERIODE_JOURS,
    MIN_PERIODE_DATE,
    resolve_periode,
)


# ``users.nombre_connexions`` (IS-1752): incremented on every successful login
# (ProConnect or magic link, never on a token refresh), never purged, and
# backfilled on 2026-09-10 from the sessions still stored at that time.
NOMBRE_CONNEXIONS_DESCRIPTION = (
    "Compteur persistant de connexions réussies du compte "
    "(users.nombre_connexions), lu au moment de l'appel : cumul depuis la "
    "création du compte, indépendant de la période demandée. Valeur plancher "
    "pour les comptes antérieurs au 2026-09-10, initialisée depuis les sessions "
    "encore présentes à cette date"
)


class StatsActiviteParams(APIModel):
    """Query parameters: an inclusive range of civil days (Europe/Paris)."""

    date_debut: date | None = Field(
        default=None,
        description=(
            "Premier jour inclus (YYYY-MM-DD, jour civil Europe/Paris). "
            f"Défaut : date_fin moins {DEFAULT_PERIODE_JOURS - 1} jours. "
            f"Minimum : {MIN_PERIODE_DATE.isoformat()}"
        ),
    )
    date_fin: date | None = Field(
        default=None,
        description=(
            "Dernier jour inclus. Défaut et maximum : aujourd'hui (Europe/Paris)"
        ),
    )
    inclure_administrateurs: bool = Field(
        default=True,
        description=(
            "Faux : le bloc actions (hors compteur systeme) ignore les actions des "
            "utilisateurs détenant un rôle global (administrateurs et éditeurs "
            "IPPER), qui sinon sont attribuées à l'OP sur lequel ils ont agi. Rôle "
            "lu au moment de l'appel. Défaut : vrai"
        ),
    )

    segmenter_par: SegmenterParEnum | None = Field(
        default=None,
        description=(
            "Ajoute au bloc retention une série de cohortes par valeur : segment "
            "(syndicat, collectivite, autre, d'après le type de l'OP principal) ou "
            "origine (chemin d'activation du compte). Défaut : aucune série"
        ),
    )

    _periode: tuple[date, date] = PrivateAttr()

    @model_validator(mode="after")
    def _resolve_periode(self):
        self._periode = resolve_periode(self.date_debut, self.date_fin)
        return self

    @property
    def periode(self) -> tuple[date, date]:
        """Resolved inclusive bounds, computed once at validation time."""
        return self._periode


class StatsPeriodeSchema(APIModel):
    """Resolved period actually used for the computation."""

    date_debut: date
    date_fin: date
    nombre_jours: int = Field(
        description=f"Bornes incluses, au plus {MAX_PERIODE_JOURS}"
    )


class StatsCompteSchema(APIModel):
    """One account created over the period, with its onboarding milestones."""

    user_id: str
    nom: str = Field(description="« Prénom Nom » du compte, sinon son email")
    date_creation: datetime = Field(
        description="Création du compte (users.created_at, Europe/Paris)"
    )
    actif: bool = Field(description="is_active = true")
    op_id: str | None = Field(
        description=(
            "OP de rattachement principal, même règle que connexions.par_utilisateur"
        )
    )
    op_nom: str | None
    segment: SegmentOpEnum = Field(
        description=(
            "Famille de l'OP principal d'après son type : syndicat (syndicats, "
            "EPCI sans fiscalité propre, PETR), collectivite (communes, EPCI à "
            "fiscalité propre, départements, régions…), autre (État, agences, "
            "autre type, ou compte sans OP)"
        )
    )
    origine: OrigineCompteEnum | None = Field(
        description=(
            "Chemin d'activation déduit, première règle vérifiée : creation_op "
            "(demande de création d'OP acceptée), demande_acces (demande d'accès "
            "acceptée), rattachement_siret (rôle direct sur l'OP du SIRET "
            "ProConnect), admin_op (autre rôle direct, attribué par un admin d'OP), "
            "admin_ipper (compte actif sans rôle sur un OP) ; null pour un compte "
            "en attente"
        )
    )
    nombre_connexions: int = Field(description=NOMBRE_CONNEXIONS_DESCRIPTION)
    premiere_connexion: datetime | None = Field(
        description=(
            "Première ligne LOGIN du journal d'activité (Europe/Paris) ; null si "
            "aucune n'est journalisée"
        )
    )
    derniere_connexion: datetime | None = Field(
        description=(
            "Dernière session ouverte (Europe/Paris), même dérivation que "
            "connexions.par_utilisateur"
        )
    )
    premier_site: datetime | None = Field(
        description=(
            "Première création, vérification (changement de statut) ou import de "
            "site par le compte (Europe/Paris)"
        )
    )
    premiere_saisie: datetime | None = Field(
        description=(
            "Première création ou modification énergétique par le compte "
            "(Europe/Paris) : PDL, "
            "consommation ou livraison de PDL, consommation d'eau, de véhicules ou "
            "d'éclairage public, armoire d'éclairage"
        )
    )
    premier_mandat: datetime | None = Field(
        description=(
            "Premier consentement de collecte (Enedis ou GRDF) donné par le compte "
            "(Europe/Paris)"
        )
    )


class StatsComptesSchema(APIModel):
    """Account counters (snapshot at request time, except ``crees_sur_periode``)."""

    total: int = Field(description="Tous les comptes, quel que soit leur statut")
    actifs: int = Field(description="Comptes avec is_active = true")
    crees_sur_periode: int = Field(
        description="Comptes créés entre date_debut et date_fin"
    )
    sans_action_90j: int = Field(
        description=(
            "Comptes créés depuis plus de 90 jours à la fin de la période et sans "
            "aucune action journalisée (audit_activity) sur ces 90 jours"
        )
    )
    jamais_connectes: int = Field(
        description=(
            "Comptes avec nombre_connexions = 0, tous statuts confondus. "
            f"{NOMBRE_CONNEXIONS_DESCRIPTION}"
        )
    )
    connexions_cumulees: int = Field(
        description=(
            "Somme de nombre_connexions sur tous les comptes. "
            f"{NOMBRE_CONNEXIONS_DESCRIPTION}"
        )
    )
    liste: list[StatsCompteSchema] = Field(
        description=(
            "Un élément par compte créé sur la période (crees_sur_periode), trié "
            "par date de création"
        )
    )


class StatsConnexionsJourSchema(APIModel):
    """Logins on one civil day."""

    date: date
    nombre_connexions: int
    nombre_utilisateurs: int = Field(
        description="Utilisateurs distincts connectés ce jour"
    )


class StatsJoursConnexionSchema(APIModel):
    """One bucket of the 'distinct login days per user' histogram."""

    nombre_jours: int = Field(
        description="Nombre de jours distincts avec au moins une connexion"
    )
    nombre_utilisateurs: int = Field(
        description="Utilisateurs ayant exactement ce nombre de jours"
    )


class StatsJoursActionSchema(APIModel):
    """One bucket of the 'distinct action days per user' histogram."""

    nombre_jours: int = Field(
        description="Nombre de jours distincts avec au moins une action"
    )
    nombre_utilisateurs: int = Field(
        description="Utilisateurs ayant exactement ce nombre de jours"
    )


class StatsConnexionsUtilisateurSchema(APIModel):
    """One entry of the by-login-count user ranking (persistent counter, not
    the ``sessions`` table)."""

    user_id: str
    nom: str = Field(description="« Prénom Nom » du compte, sinon son email")
    op_id: str | None = Field(
        description=(
            "OP de rattachement principal : OP d'un rôle direct dont le SIREN "
            "correspond au SIRET ProConnect du compte (même critère que la colonne "
            "« Organisme public » de l'export utilisateurs), sinon premier OP à "
            "rôle direct dans l'ordre de l'export (rôle, nom d'OP) ; None sans "
            "rôle direct sur un OP"
        )
    )
    op_nom: str | None
    nombre_connexions: int = Field(description=NOMBRE_CONNEXIONS_DESCRIPTION)
    derniere_connexion: datetime | None = Field(
        description=(
            "Dernière session ouverte (Europe/Paris), même dérivation que le "
            "last_login_at de l'API interne ; None si plus aucune session en base "
            "(les sessions expirées depuis plus de 30 jours sont purgées)"
        )
    )
    actif: bool = Field(description="is_active = true")


class StatsConnexionsSchema(APIModel):
    """Logins over the period, derived from the LOGIN rows of the activity
    journal (one row per ProConnect or magic link login, never on a token
    refresh, never purged). ``par_utilisateur`` is the exception: it ranks the
    persistent ``users.nombre_connexions`` counter, whatever the period."""

    total: int = Field(
        description=(
            "Connexions sur la période : lignes LOGIN du journal d'activité "
            "(audit_activity), une par connexion ProConnect ou lien magique, jamais "
            "sur un rafraîchissement de jeton. Historique initialisé depuis les "
            "sessions encore présentes au déploiement du journal des connexions "
            "(30 jours environ) : partiel avant cette date"
        )
    )
    utilisateurs_distincts: int
    par_jour: list[StatsConnexionsJourSchema] = Field(
        description="Un élément par jour de la période, y compris les jours sans connexion"
    )
    jours_de_connexion_par_utilisateur: list[StatsJoursConnexionSchema] = Field(
        description="Histogramme brut : nombre_jours distincts de connexion → nombre_utilisateurs"
    )
    par_utilisateur: list[StatsConnexionsUtilisateurSchema] = Field(
        description=(
            "Top 50 des comptes par nombre_connexions décroissant (départage sur "
            "user_id), compteurs à 0 exclus. Fondé sur le compteur persistant et "
            "non sur les sessions : indépendant de la période demandée"
        )
    )


class StatsActionsJourSchema(APIModel):
    """User actions on one civil day, split by raw ``entity_type``."""

    date: date
    par_entite: dict[str, int] = Field(
        description="Clés = valeurs brutes de audit_activity.entity_type"
    )


class StatsActionsEntiteActionSchema(APIModel):
    """One (entity_type, action) bucket."""

    entity_type: str
    action: str
    count: int
    gestes: int = Field(
        description=(
            "Requêtes distinctes (request_id) dans ce couple : créer un site de 10 "
            "bâtiments écrit 11 lignes de journal et compte un geste dans site/CREATE "
            "et un dans batiment/CREATE. Ne s'additionne donc pas entre couples. "
            "Lignes sans request_id non comptées"
        )
    )


class StatsActionsOrganismeJourSchema(APIModel):
    """Actions of one organisme public on one civil day."""

    date: date
    nombre_actions: int


class StatsActionsOrganismeSchema(APIModel):
    """Actions of one organisme public over the period."""

    op_id: str
    op_nom: str
    nombre_actions: int
    par_entite: dict[str, int]
    utilisateurs_distincts: int
    jours_actifs: int = Field(description="Jours distincts avec au moins une action")
    derniere_action: datetime = Field(
        description="Horodatage de la dernière action (Europe/Paris)"
    )
    par_jour: list[StatsActionsOrganismeJourSchema] = Field(
        description="Uniquement les jours avec au moins une action"
    )


SOURCE_DESCRIPTION = (
    "Canal de l'action d'un compte (audit_activity.source) : ui (application), "
    "mcp (assistants IA) ; null pour les lignes antérieures à l'ajout de la "
    "colonne. Les actions de l'API partenaire et des tâches automatiques n'ont "
    "pas de compte : elles sont comptées dans actions.systeme"
)


class StatsActionsSourceSchema(APIModel):
    """User actions of one channel over the period."""

    source: str | None = Field(description=SOURCE_DESCRIPTION)
    nombre_actions: int
    utilisateurs_distincts: int


class StatsActionsSourceUtilisateurSchema(APIModel):
    """Actions of one user through one channel over the period."""

    source: str | None = Field(description=SOURCE_DESCRIPTION)
    nombre_actions: int


class StatsActionsUtilisateurSchema(APIModel):
    """One entry of the by-actions user ranking."""

    user_id: str
    nom: str | None = Field(description="user_name dénormalisé au moment de l'action")
    op_id: str | None = Field(description="OP sur lequel l'utilisateur a le plus agi")
    op_nom: str | None
    nombre_actions: int
    nombre_connexions: int = Field(
        description=f"{NOMBRE_CONNEXIONS_DESCRIPTION}. 0 si le compte n'existe plus"
    )
    par_source: list[StatsActionsSourceUtilisateurSchema] = Field(
        description="Actions de l'utilisateur par canal, triées par nombre décroissant"
    )


class StatsActionsSchema(APIModel):
    """User-initiated actions (``audit_activity`` rows with a ``user_id``) over
    the period. System actions (``user_id`` NULL) only appear in ``systeme``."""

    total: int = Field(description="Actions initiées par un utilisateur")
    systeme: int = Field(
        description="Actions système (user_id NULL), hors des autres compteurs"
    )
    utilisateurs_contributeurs: int = Field(
        description="Utilisateurs distincts ayant agi"
    )
    organismes_actifs: int = Field(description="OP distincts avec au moins une action")
    par_jour: list[StatsActionsJourSchema] = Field(
        description="Un élément par jour de la période, y compris les jours sans action"
    )
    par_entite_et_action: list[StatsActionsEntiteActionSchema]
    jours_actifs_par_utilisateur: list[StatsJoursActionSchema] = Field(
        description=(
            "Histogramme brut : nombre_jours distincts avec au moins une action → "
            "nombre_utilisateurs, sur les utilisateurs_contributeurs"
        )
    )
    par_organisme: list[StatsActionsOrganismeSchema] = Field(
        description=(
            "Tous les OP avec au moins une action, triés par nombre_actions décroissant. "
            "Les actions sans op_id n'y figurent pas"
        )
    )
    par_utilisateur: list[StatsActionsUtilisateurSchema] = Field(
        description="Top 50 des utilisateurs par nombre_actions décroissant"
    )
    par_source: list[StatsActionsSourceSchema] = Field(
        description=(
            "Actions par canal, triées par nombre décroissant ; la somme des "
            "nombre_actions égale total"
        )
    )


CELLULE_COHORTE_DESCRIPTION = (
    "null tant que la semaine S+{n} n'est pas entièrement écoulée à date_fin, "
    "0 pour une cohorte sans compte dont la semaine est écoulée"
)


class StatsCohorteSchema(APIModel):
    """Accounts created in one ISO week and how many came back later."""

    semaine: date = Field(
        description="Lundi de la semaine de création des comptes (Europe/Paris)"
    )
    taille: int = Field(description="Comptes créés cette semaine (jusqu'à date_fin)")
    actifs_s1: int | None = Field(
        description=(
            "Comptes de la cohorte avec au moins une action (hors connexion) la "
            "semaine suivant leur création ; " + CELLULE_COHORTE_DESCRIPTION.format(n=1)
        )
    )
    actifs_s4: int | None = Field(
        description=(
            "Idem, 4 semaines après la création ; "
            + CELLULE_COHORTE_DESCRIPTION.format(n=4)
        )
    )
    actifs_s12: int | None = Field(
        description=(
            "Idem, 12 semaines après la création ; "
            + CELLULE_COHORTE_DESCRIPTION.format(n=12)
        )
    )
    revenus_s1: int | None = Field(
        description=(
            "Comptes de la cohorte avec au moins une connexion (ligne LOGIN) la "
            "semaine suivant leur création ; " + CELLULE_COHORTE_DESCRIPTION.format(n=1)
        )
    )
    revenus_s4: int | None = Field(
        description=(
            "Idem, 4 semaines après la création ; "
            + CELLULE_COHORTE_DESCRIPTION.format(n=4)
        )
    )
    revenus_s12: int | None = Field(
        description=(
            "Idem, 12 semaines après la création ; "
            + CELLULE_COHORTE_DESCRIPTION.format(n=12)
        )
    )


class StatsSerieCohortesSchema(APIModel):
    """Cohorts restricted to the accounts of one segment or origin."""

    valeur: str | None = Field(
        description=(
            "Valeur de la dimension segmenter_par (segment ou origine du compte, "
            "voir comptes.liste) ; null = origine inconnue (compte en attente)"
        )
    )
    cohortes: list[StatsCohorteSchema]


class StatsRetentionSchema(APIModel):
    """Weekly retention cohorts, anchored on the account creation date."""

    cohortes: list[StatsCohorteSchema] = Field(
        description=(
            "26 cohortes hebdomadaires, de la semaine de date_fin moins 25 semaines "
            "à celle de date_fin, indépendamment de date_debut : les 13 plus "
            "anciennes ont toujours leur S+12 écoulée. Toutes les semaines "
            "figurent, y compris sans compte créé"
        )
    )
    segmenter_par: SegmenterParEnum | None = Field(
        description="Dimension des séries, null sans paramètre segmenter_par"
    )
    series: list[StatsSerieCohortesSchema] = Field(
        description=(
            "Une série par valeur de la dimension, toutes valeurs présentes ; la "
            "somme des tailles d'une semaine égale la taille de la cohorte globale. "
            "Vide sans paramètre segmenter_par"
        )
    )


class PartnerStatsActiviteResponse(APIModel):
    """Platform usage statistics over a period for partner reporting tools."""

    periode: StatsPeriodeSchema
    comptes: StatsComptesSchema
    connexions: StatsConnexionsSchema
    actions: StatsActionsSchema
    retention: StatsRetentionSchema
