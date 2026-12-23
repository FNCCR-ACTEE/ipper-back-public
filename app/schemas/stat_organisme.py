"""Schemas for the partner per-organisme statistics endpoint
(``GET /partner/v1/stats/organismes``)."""

from datetime import datetime

from pydantic import Field

from app.enums.couverture_organisme import CouvertureOrganismeEnum
from app.schemas.base import APIModel


# audit_activity only exists since 2026-03-31: every figure derived from it
# ignores what happened before.
HISTORIQUE_AUDIT = "journal des actions (audit_activity), alimenté depuis le 2026-03-31"

DERNIERE_MODIFICATION = (
    "Dernière modification d'un site = la plus récente entre site.updated_at, le "
    "updated_at de ses bâtiments et la dernière action utilisateur du "
    f"{HISTORIQUE_AUDIT} sur le site, un de ses enfants (bâtiment, rattachement de "
    "PDL) ou une consommation d'un PDL qui lui est rattaché"
)


class StatsOrganismesParams(APIModel):
    """Query parameters of the per-organisme statistics."""

    inclure_herites: bool = Field(
        default=False,
        description=(
            "Vrai : ajoute les OP couverts seulement par un rôle hérité d'un compte "
            "sans rôle global IPPER, comme les communes travaillées par leur "
            "groupement. Défaut : faux"
        ),
    )


class StatsOrganismeSchema(APIModel):
    """Usage and data-completion figures of one organisme public."""

    op_id: str
    op_nom: str
    type_op: str = Field(description="Valeur brute de organisme_public.type_op")
    couverture: CouvertureOrganismeEnum = Field(
        description=(
            "directe : au moins un rôle direct sur l'OP ; heritee : seulement des "
            "rôles hérités (avec inclure_herites)"
        )
    )
    utilisateurs: int = Field(
        description=(
            "Utilisateurs distincts détenant un rôle direct sur l'OP, hors comptes "
            "à rôle global IPPER ; 0 pour un OP de couverture heritee"
        )
    )
    utilisateurs_herites: int = Field(
        description=(
            "Utilisateurs distincts détenant un rôle hérité sur l'OP, hors comptes "
            "à rôle global IPPER"
        )
    )
    premiere_connexion: datetime = Field(
        description=(
            "Date d'arrivée de l'OP sur la plateforme (Europe/Paris) : création "
            "(première connexion) du plus ancien compte d'un agent de l'OP (SIRET "
            "ProConnect commençant par son SIREN) déjà connecté ; à défaut, du plus "
            "ancien compte à rôle direct déjà connecté ; à défaut, du plus ancien "
            "compte à rôle direct. Comptes à rôle global IPPER exclus des deux "
            "premiers niveaux. Un compte rattaché à de nombreux OP ne leur donne "
            "donc pas sa date ; un compte créé avant son rattachement à l'OP avance "
            "toujours cette date (le rôle n'est pas daté). Pour un OP de couverture "
            "heritee, même règle sur les comptes à rôle hérité, hors rôle global"
        )
    )
    premiere_action: datetime | None = Field(
        description=(
            "Première action d'un utilisateur sur l'OP, hors utilisateurs à rôle "
            f"global (Europe/Paris), d'après le {HISTORIQUE_AUDIT} ; None sans action"
        )
    )
    derniere_action: datetime | None = Field(
        description="Dernière action, même périmètre que premiere_action"
    )
    premier_site_cree: datetime | None = Field(
        description=(
            "Première création de site par formulaire (CREATE sur site), même "
            "périmètre que premiere_action ; None si aucune. Les sites importés ou "
            "chargés par l'équipe data n'ont pas de trace de création et ne "
            "comptent pas"
        )
    )
    sites: int
    sites_complets: int = Field(
        description="Sites avec est_incomplet = false (voir completionSites.complets)"
    )
    sites_verifies: int = Field(description="Sites avec est_verifie = true")
    sites_avec_pdl: int = Field(
        description="Sites rattachés à au moins un PDL (distribution_pdl)"
    )
    sites_modifies_3_mois: int = Field(
        description=f"Sites modifiés depuis moins de 3 mois. {DERNIERE_MODIFICATION}"
    )
    sites_modifies_6_mois: int = Field(
        description="Sites modifiés depuis moins de 6 mois (inclut les 3 mois)"
    )
    sites_modifies_12_mois: int = Field(
        description=(
            "Sites modifiés depuis moins de 12 mois (inclut les 6 mois) ; "
            "sites - sites_modifies_12_mois = fiches dormantes"
        )
    )
    sites_touches_par_collectivite: int = Field(
        description=(
            "Sites sur lesquels un utilisateur sans rôle global IPPER a agi : le "
            "site, un de ses enfants (bâtiment, rattachement de PDL) ou une "
            "consommation d'un PDL qui lui est rattaché, d'après le "
            f"{HISTORIQUE_AUDIT}. Contrairement aux compteurs sites_modifies_*, "
            "insensible aux chargements en masse de l'équipe data, qui mettent à "
            "jour site.updated_at"
        )
    )
    pdls: int = Field(description="PDL de l'OP (pdl.op_id)")
    pdls_avec_consommation: int = Field(
        description=(
            "PDL ayant au moins une consommation (saisie ou remontée "
            "automatiquement, par exemple par Enedis), au moins une livraison "
            "(hors réseau) ou, pour un compteur d'eau, au moins une année saisie"
        )
    )
    annees_consommation_vehicules: list[int] = Field(
        description="Années renseignées dans consommation_vehicule, croissantes"
    )
    annees_consommation_eclairage_public: list[int] = Field(
        description=(
            "Années renseignées dans consommation_eclairage_public, croissantes"
        )
    )


class PartnerStatsOrganismesResponse(APIModel):
    """One line per organisme public carrying at least one direct role (plus,
    on request, those covered by inheritance), for partner reporting tools
    (thresholds and cohorts are left to the caller)."""

    date_calcul: datetime = Field(
        description="Instant du calcul (Europe/Paris) : photo, sans période"
    )
    organismes: list[StatsOrganismeSchema] = Field(
        description=(
            "OP sur lesquels au moins un utilisateur détient un rôle direct "
            "(même périmètre que totals.organismesAvecCompte de /stats), plus ceux "
            "couverts par héritage avec inclure_herites, triés par op_id"
        )
    )
