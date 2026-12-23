"""Schemas for the partner data-collection statistics endpoint
(``GET /partner/v1/stats/collecte``)."""

from datetime import date, datetime

from pydantic import Field

from app.schemas.base import APIModel


class StatsConsentementMoisSchema(APIModel):
    """Consents granted during one calendar month."""

    mois: str = Field(description="AAAA-MM (Europe/Paris)")
    accordes: int = Field(
        description="Consentements accordés ce mois-là, révoqués depuis compris"
    )


class StatsConsentementsProviderSchema(APIModel):
    """Data-collection consents of one provider."""

    provider: str = Field(description="enedis ou grdf")
    actifs: int = Field(description="Consentements au statut active")
    revoques: int = Field(description="Consentements au statut revoked (historique)")
    organismes: int = Field(description="OP distincts avec un consentement actif")
    par_mois: list[StatsConsentementMoisSchema] = Field(
        description="Mois avec au moins un consentement accordé, ordre chronologique"
    )


class StatsPdlElectriciteSchema(APIModel):
    """Electricity PDLs along the Enedis automatic collection chain. Each
    counter is a subset of the previous one, except ``avec_prm``."""

    total: int = Field(description="PDL dont type_energie = electricite")
    avec_prm: int = Field(description="Identifiant au format PRM (14 chiffres)")
    reconnus_enedis: int = Field(
        description=(
            "PRM reconnu par Enedis lors de la vérification SGE (distributeur = "
            "enedis) : seuls ces PDL sont collectés"
        )
    )
    couverts_consentement: int = Field(
        description="Reconnus par Enedis et dont l'OP a un consentement Enedis actif"
    )
    synchronises: int = Field(
        description=(
            "Couverts par un consentement et dont la dernière tentative de "
            "collecte Enedis a réussi (pdl_sync_state : last_success_at "
            "renseigné et last_error vide)"
        )
    )
    historique_complet: int = Field(
        description=(
            "Synchronisés et dont l'historique de 36 mois a été récupéré "
            "(backfill_completed_at renseigné)"
        )
    )


class StatsEchecCollecteSchema(APIModel):
    """PDLs covered by the collection (valid PRM on the Enedis network, active
    Enedis consent of their OP) whose last attempt failed, per SGE code."""

    code: str = Field(
        description=(
            "Code SGE de la dernière tentative (ex. SGT4G2 consentement refusé, "
            "SGT4F6 point introuvable) ; inconnu sans code"
        )
    )
    pdls: int


class StatsRelevesSemaineSchema(APIModel):
    """Monthly readings written by the Enedis collection during one week."""

    semaine: date = Field(description="Lundi de la semaine (Europe/Paris)")
    releves: int = Field(
        description=(
            "Relevés mensuels créés ou mis à jour par la collecte Enedis (actions "
            "système « Système (Enedis) » du journal sur consommation_pdl)"
        )
    )


class PartnerStatsCollecteResponse(APIModel):
    """Automatic consumption collection: consents, PDL chain, failures and
    weekly volume. A snapshot at request time, no personal data."""

    date_calcul: datetime
    consentements: list[StatsConsentementsProviderSchema] = Field(
        description="Un élément par fournisseur de données (enedis, grdf)"
    )
    pdl_electricite: StatsPdlElectriciteSchema
    echecs: list[StatsEchecCollecteSchema] = Field(
        description="Échecs par code, du plus fréquent au moins fréquent"
    )
    releves_par_semaine: list[StatsRelevesSemaineSchema] = Field(
        description=(
            "Les 26 dernières semaines, la semaine en cours comprise, semaines "
            "sans relevé incluses (0)"
        )
    )
