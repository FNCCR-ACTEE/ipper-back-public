"""Schemas for the partner crossed counters endpoint
(``GET /partner/v1/stats/croisements``)."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import APIModel


class StatsCroisementSiteSchema(APIModel):
    """Sites of one OP meeting exactly one combination of criteria. No surface:
    a line of a single site would give its own."""

    op_id: str | None = Field(
        description=(
            "OP couvert par un rôle direct ou hérité (périmètre de "
            "/stats/organismes?inclureHerites=true) ; None pour tous les autres, "
            "regroupés"
        )
    )
    complet: bool = Field(description="est_incomplet = false")
    avec_batiment: bool = Field(description="Au moins un bâtiment")
    avec_pdl: bool = Field(description="Au moins un PDL rattaché (distribution_pdl)")
    avec_donnee: bool = Field(
        description=(
            "Un PDL rattaché a au moins une consommation, au moins une livraison "
            "(hors réseau) ou, pour un compteur d'eau, au moins une année saisie"
        )
    )
    avec_trois_mois_donnee: bool = Field(
        description=(
            "Un PDL rattaché a au moins 3 mois dans consommation_pdl, hors totaux "
            "annuels ou, hors réseau, au moins 3 mois de calendrier entre sa "
            "première et sa dernière livraison"
        )
    )
    verifie: bool = Field(description="est_verifie = true")
    revu: bool = Field(
        description=(
            "Un utilisateur sans rôle global IPPER a agi sur le site, un de ses "
            "enfants ou une consommation d'un PDL rattaché (même règle que "
            "sitesTouchesParCollectivite de /stats/organismes)"
        )
    )
    sites: int
    batiments: int


class StatsCroisementBatimentSchema(APIModel):
    """Buildings of the whole platform meeting exactly one combination of
    criteria (raw column values, no OP)."""

    site_complet: bool = Field(description="est_incomplet = false sur le site")
    site_verifie: bool = Field(description="est_verifie = true sur le site")
    site_revu: bool = Field(description="Même règle que revu dans le bloc sites")
    type_op: str = Field(description="organisme_public.type_op")
    usage: str | None = Field(description="batiment.usage_principal")
    chauffe_refroidi: bool | None = Field(description="batiment.est_chauffe_refroidi")
    niveau_hpe: str = Field(description="batiment.niveau_hpe")
    periode_construction: str = Field(
        description=(
            "Mêmes tranches que batimentsParPeriodeConstruction de /stats ; "
            "non_renseigne sans année"
        )
    )
    source_surface: str | None = Field(description="batiment.source_surface_plancher")
    batiments: int
    batiments_avec_surface: int
    surface_m2: float


class PartnerStatsCroisementsResponse(APIModel):
    """Counters per observed combination of criteria, so that a caller can cross
    them. The business rules stay in IPPER; no list of sites or buildings."""

    date_calcul: datetime = Field(description="Instant du calcul (Europe/Paris)")
    sites: list[StatsCroisementSiteSchema]
    batiments: list[StatsCroisementBatimentSchema]
