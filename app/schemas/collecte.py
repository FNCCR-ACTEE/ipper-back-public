"""Schemas of the MCP toolbox about the Enedis readings collection: consent of
an OP and collection status of one PDL."""

from datetime import date, datetime
from uuid import UUID

from pydantic import Field

from app.enums.etat_collecte_pdl import EtatCollectePdlEnum
from app.schemas.base import APIModel
from app.schemas.consentement import (
    ConsentementCollecteAdminResponse,
    OrganismePublicConsentementSummary,
)


class ConsentementOrganismeResponse(APIModel):
    """Enedis consent of an OP as the MCP presents it: the API's admin row of
    the active consent (``None`` when there is none), the OP, the collection
    counters and the environment flags."""

    organisme_public: OrganismePublicConsentementSummary
    consentement_enedis_actif: bool = Field(
        description=(
            "Vrai si l'organisme a un consentement Enedis actif : les consommations "
            "de ses PDL électricité sont alors collectées automatiquement."
        )
    )
    consentement: ConsentementCollecteAdminResponse | None = Field(
        default=None,
        description="Consentement actif (qui l'a accordé, quand) ; absent sinon.",
    )
    nombre_pdl_electricite_enedis: int = Field(
        description="PDL électricité de l'organisme portant un identifiant PRM (14 chiffres)."
    )
    nombre_pdl_historique_en_attente: int = Field(
        description=(
            "PDL éligibles dont l'historique complet de consommations n'a pas encore "
            "été récupéré (collecte planifiée ou en cours)."
        )
    )
    collecte_enedis_active: bool = Field(
        description="Interrupteur global de la collecte Enedis sur cet environnement."
    )
    collecte_simulee: bool = Field(
        description=(
            "Vrai si l'environnement utilise le mock du SGE Enedis : les consommations "
            "renvoyées sont alors simulées, le signaler à l'utilisateur."
        )
    )


class StatutCollectePdlResponse(APIModel):
    pdl_id: UUID
    pdl_identifier: str
    op_id: str
    type_energie: str
    distributeur: str | None = None
    etat: EtatCollectePdlEnum = Field(
        description="Synthèse de l'état de la collecte, à lire en premier."
    )
    est_eligible_enedis: bool = Field(
        description="PDL électricité à identifiant PRM dont le distributeur est Enedis."
    )
    consentement_enedis_actif: bool
    collecte_simulee: bool = Field(
        description="Vrai si les consommations viennent du mock SGE (données simulées)."
    )
    historique_en_attente: bool = Field(
        description="L'historique complet n'a pas encore été récupéré avec succès."
    )
    historique_complet_le: datetime | None = None
    derniere_tentative_le: datetime | None = None
    dernier_succes_le: datetime | None = None
    derniere_erreur: str | None = None
    dernier_code_sge: str | None = Field(
        default=None,
        description="Code de rejet SGE de la dernière tentative (ex. SGT4G2 = consentement refusé par Enedis).",
    )
    fenetre_debut: date | None = Field(
        default=None, description="Début de la dernière fenêtre de collecte demandée."
    )
    fenetre_fin: date | None = None
    derniere_consommation_le: datetime | None = Field(
        default=None, description="Date de la consommation la plus récente enregistrée."
    )
