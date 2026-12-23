"""Schemas for the partner global statistics endpoint (``GET /partner/v1/stats``)."""

from pydantic import Field

from app.schemas.base import APIModel


class StatsTotalsSchema(APIModel):
    """Platform-wide entity counts."""

    organismes_publics: int = Field(
        description=(
            "Référentiel complet : toutes les lignes de organisme_public, avec ou "
            "sans compte utilisateur ; voir organismes_avec_compte pour les OP "
            "réellement représentés sur la plateforme"
        )
    )
    organismes_avec_compte: int = Field(
        description=(
            "OP distincts sur lesquels au moins un utilisateur détient un rôle "
            "direct (rôles hérités exclus), quel que soit le statut du compte"
        )
    )
    sites: int
    batiments: int
    batiments_avec_rnb: int = Field(
        description="Bâtiments ayant au moins un identifiant RNB apparié"
    )
    surface_plancher_totale: float = Field(
        description=(
            "Somme des surface_totale des sites, en m² (NULL ignorés). Inclut le "
            "fallback site.surface_plancher quand aucun bâtiment du site n'a de "
            "surface ; voir surface_plancher_batiments pour la somme bâtiments seule"
        )
    )
    surface_plancher_batiments: float = Field(
        description=(
            "Somme des surface_plancher des bâtiments, en m² (NULL ignorés). "
            "Sans le fallback site, contrairement à surface_plancher_totale"
        )
    )
    pdls: int
    utilisateurs_actifs: int = Field(description="Comptes avec is_active = true")
    utilisateurs_total: int = Field(
        description="Tous les comptes utilisateurs, quel que soit leur statut"
    )


class StatsRepartitionEntrySchema(APIModel):
    """One bucket of a group-by repartition. ``label`` is the raw stored value
    (``None`` bucket is exposed as ``"non_renseigne"``, booleans as ``"true"`` /
    ``"false"``)."""

    label: str
    count: int


class StatsCompletionBatimentsSchema(APIModel):
    """Completion counters over all batiments (each field counts the batiments
    where the datum is filled in; divide by ``total`` for a rate)."""

    total: int
    adresse: int = Field(
        description=(
            "Adresse principale normalisée (BAN) ou adresse manuelle, règle de "
            "complétude d'IPPER ; un libellé d'import non résolu ne compte pas"
        )
    )
    nom: int = Field(description='Nom non vide (les imports écrivent "" à défaut)')
    usage_principal: int
    annee_construction: int
    surface_plancher: int


class StatsCompletionSitesSchema(APIModel):
    """Completion counters over all sites (each field counts the sites where
    the datum is filled in; divide by ``total`` for a rate)."""

    total: int
    adresse: int = Field(
        description=(
            "Adresse principale normalisée (BAN) ou adresse manuelle, règle de "
            "complétude d'IPPER ; un libellé d'import non résolu ne compte pas"
        )
    )
    nom: int = Field(description='Nom non vide (les imports écrivent "" à défaut)')
    usage_principal: int
    verifies: int = Field(
        description=(
            "Sites avec est_verifie = true. Le statut passe à vrai par l'action "
            "explicite « Vérifier le site » (POST /sites/{id}/verifier, droit "
            "d'écriture requis) et seulement si le site a une adresse principale "
            "normalisée, un usage principal, une emprise et au moins une parcelle "
            "cadastrale, et si chacun de ses bâtiments a un usage, une adresse "
            "normalisée, au moins un identifiant RNB, une surface plancher, "
            "l'information chauffé/refroidi et une emprise ; un site créé via "
            "POST /sites avec est_verifie = true le reste aux mêmes conditions. Il "
            "repasse automatiquement à faux dès qu'une modification rend le site "
            "ou l'un de ses bâtiments incomplet. Les imports créent toujours des "
            "sites non vérifiés et le statut n'est pas modifiable par PATCH"
        )
    )
    complets: int = Field(
        description=(
            "Sites avec est_incomplet = false : mêmes conditions que la "
            "vérification (site et chacun de ses bâtiments complets), sans "
            "l'action explicite. Le drapeau est recalculé à chaque modification du "
            "site ou d'un bâtiment ; les sites chargés en masse ne sont à jour "
            "qu'après un recalcul global"
        )
    )
    avec_pdl: int = Field(
        description="Sites rattachés à au moins un PDL (distribution_pdl)"
    )


class StatsDiversSchema(APIModel):
    """Assorted platform-wide counters."""

    parcelles: int = Field(
        description=(
            "Rattachements site/parcelle (une parcelle rattachée à N sites "
            "compte N fois)"
        )
    )
    parcelles_distinctes: int = Field(
        description="Références cadastrales distinctes, tous sites confondus"
    )
    batiments_chauffes_refroidis: int = Field(
        description=(
            "est_chauffe_refroidi = true ; voir repartition_batiments_chauffe_refroidi "
            "pour distinguer false de non renseigné"
        )
    )
    batiments_niveau_hpe_renseigne: int = Field(
        description="niveau_hpe présent et différent de 'non_renseigne'"
    )


class StatsActiviteSchema(APIModel):
    """Activity counters over a rolling 7-day window ending at request time."""

    utilisateurs_actifs_7j: int = Field(
        description=(
            "Utilisateurs distincts ayant ouvert une session (connexion) au cours "
            "des 7 derniers jours"
        )
    )
    interactions_7j: int = Field(
        description=(
            "Actions métier journalisées (audit_activity) initiées par un "
            "utilisateur au cours des 7 derniers jours ; les actions système "
            "(user_id NULL) sont exclues"
        )
    )


class StatsTopSiteSchema(APIModel):
    """One entry of the by-surface site ranking."""

    site_id: str
    nom: str
    op_id: str
    op_nom: str
    nombre_batiments: int
    surface_totale: float


class StatsPeriodeConstructionSchema(APIModel):
    """Bâtiments of one construction period."""

    periode: str = Field(
        description=(
            "avant_1948 (≤ 1947), 1948_1970, 1971_2000, apres_2000 (≥ 2001) ou "
            "non_renseigne (annee_construction NULL) — mêmes tranches que le "
            "filtre « Année de construction » de la carte IPPER"
        )
    )
    batiments: int
    surface_m2: float = Field(
        description="Somme des surface_plancher des bâtiments de la tranche (NULL ignorés)"
    )


class StatsSurfaceUsageSchema(APIModel):
    """Bâtiments and floor area of one usage."""

    usage: str = Field(
        description=(
            "Valeur brute de batiment.usage_principal (NULL → non_renseigne). "
            "AUTRES regroupe aussi les usages vides normalisés par la migration "
            "du 2026-08-06"
        )
    )
    batiments: int
    batiments_avec_surface: int
    surface_m2: float


class StatsClasseSurfaceSchema(APIModel):
    """Sites of one floor-area class."""

    classe: str = Field(
        description=(
            "Classe de site.surface_totale : moins_500, 500_1000 (500 inclus), "
            "1000_5000 (1 000 inclus), 5000_plus (5 000 inclus) ou non_renseigne "
            "(NULL ou 0, site sans surface connue)"
        )
    )
    sites: int
    surface_m2: float


class StatsSurfaceSourceSchema(APIModel):
    """Floor area per data origin."""

    source: str = Field(
        description=(
            "batiment.source_surface_plancher : utilisateur, urbs, operat, bdnb "
            "(liste ouverte) ; non_renseigne pour une surface sans source. La "
            "colonne a été rétro-remplie le 2026-09-02 : utilisateur s'il existait "
            "une trace d'audit, sinon urbs"
        )
    )
    batiments: int = Field(description="Bâtiments avec une surface plancher renseignée")
    surface_m2: float


class StatsConsommationMoisSchema(APIModel):
    """Consumption of one calendar month and one energy."""

    mois: str = Field(description="AAAA-MM")
    energie: str = Field(description="pdl.type_energie")
    kwh: float = Field(
        description=(
            "Somme des consommations retenues (source_retenue, sinon saisie, sinon "
            "remontée API), en kWh"
        )
    )
    kwh_telereleves: float = Field(
        description="Part de kwh dont la valeur retenue est la remontée API (Enedis)"
    )
    pdls: int = Field(description="PDL distincts avec une consommation ce mois-là")


class StatsConsommationsAnneeSchema(APIModel):
    """Consumptions entered or collected for the current calendar year."""

    annee: int = Field(description="Année civile en cours (Europe/Paris)")
    kwh_total: float = Field(
        description=(
            "Somme des consommations retenues des mois de l'année, tous PDL réseau "
            "et toutes énergies confondus, en kWh"
        )
    )
    pdls_avec_consommation: int = Field(
        description="PDL avec au moins une consommation sur l'année"
    )


class PartnerStatsResponse(APIModel):
    """Global platform statistics for partner reporting tools."""

    totals: StatsTotalsSchema
    repartition_op_par_type: list[StatsRepartitionEntrySchema]
    repartition_usages_batiments: list[StatsRepartitionEntrySchema]
    repartition_pdl_par_energie: list[StatsRepartitionEntrySchema]
    repartition_batiments_niveau_hpe: list[StatsRepartitionEntrySchema] = Field(
        description=(
            "GROUP BY batiment.niveau_hpe : non_renseigne, non_atteint, en_cours, "
            "atteint"
        )
    )
    repartition_batiments_chauffe_refroidi: list[StatsRepartitionEntrySchema] = Field(
        description="GROUP BY batiment.est_chauffe_refroidi : true, false, non_renseigne"
    )
    repartition_utilisateurs_par_type_op: list[StatsRepartitionEntrySchema] = Field(
        description=(
            "Utilisateurs distincts par type_op des OP où ils détiennent un rôle "
            "direct (rôles hérités exclus) ; un utilisateur multi-OP compte dans "
            "chaque type"
        )
    )
    repartition_organismes_avec_compte_par_type: list[StatsRepartitionEntrySchema] = (
        Field(
            description=(
                "OP distincts avec au moins un rôle direct (rôles hérités exclus), "
                "ventilés par type_op ; un OP compte une fois quel que soit son nombre "
                "d'utilisateurs. Même tri que repartition_utilisateurs_par_type_op "
                "(compte décroissant puis type)"
            )
        )
    )
    completion_batiments: StatsCompletionBatimentsSchema
    completion_sites: StatsCompletionSitesSchema
    divers: StatsDiversSchema
    activite: StatsActiviteSchema
    top_sites_par_surface: list[StatsTopSiteSchema]
    batiments_par_periode_construction: list[StatsPeriodeConstructionSchema] = Field(
        description="Bâtiments et m² par période de construction, ordre chronologique"
    )
    surfaces_par_usage: list[StatsSurfaceUsageSchema] = Field(
        description="Bâtiments et m² par usage principal, surface décroissante"
    )
    sites_par_classe_surface: list[StatsClasseSurfaceSchema] = Field(
        description="Sites et m² par classe de surface, de la plus petite à la plus grande"
    )
    surfaces_par_source: list[StatsSurfaceSourceSchema] = Field(
        description="Surface plancher des bâtiments par origine de la donnée"
    )
    consommations_annee: StatsConsommationsAnneeSchema
    consommations_par_mois: list[StatsConsommationMoisSchema] = Field(
        description=(
            "Consommations mensuelles des PDL réseau par énergie, sur les 36 "
            "derniers mois civils complets (Europe/Paris) ; seuls les couples "
            "mois × énergie avec au moins une consommation sont listés"
        )
    )
