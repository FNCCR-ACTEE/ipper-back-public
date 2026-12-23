"""Where the Enedis readings collection stands, for one OP and for one PDL.

The collection itself is automatic (consent on the OP, verification and
backfill tasks on the worker); these readers only assemble its state for the
MCP tools, from the consent rows, the per-PDL watermark (``pdl_sync_state``)
and the environment flags.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_enedis_sge_settings
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.etat_collecte_pdl import EtatCollectePdlEnum
from app.models import PDL
from app.models.organisme_public import OrganismePublic
from app.models.pdl import PDLElectricite
from app.models.pdl_sync_state import PDLSyncState
from app.schemas.collecte import (
    ConsentementOrganismeResponse,
    StatutCollectePdlResponse,
)
from app.schemas.consentement import OrganismePublicConsentementSummary
from app.services import (
    consentement as consentement_service,
    enedis_sync as enedis_sync_service,
    pdl as pdl_service,
)


async def get_consentement_organisme(
    db: AsyncSession, op: OrganismePublic
) -> ConsentementOrganismeResponse:
    """Active Enedis consent of an OP, its collection counters and the
    environment flags (collection switch, SGE mock)."""
    consentements = await consentement_service.list_consentements(
        db, op_id=op.id, provider=ConsentementProviderEnum.enedis
    )
    actif = next(
        (c for c in consentements if c.status == ConsentementCollecteStatutEnum.active),
        None,
    )
    sge = get_enedis_sge_settings()
    return ConsentementOrganismeResponse(
        organisme_public=OrganismePublicConsentementSummary.model_validate(
            op, from_attributes=True
        ),
        consentement_enedis_actif=actif is not None,
        consentement=actif,
        nombre_pdl_electricite_enedis=(
            await enedis_sync_service.count_prm_electricity_pdls(db, op.id)
        ),
        nombre_pdl_historique_en_attente=(
            await enedis_sync_service.count_pending_backfill_pdls(db, op.id)
        ),
        collecte_enedis_active=sge.sync_enabled,
        collecte_simulee=sge.mock_enabled,
    )


def etat_collecte_pdl(
    *,
    pdl: PDL,
    consentement_actif: bool,
    state: PDLSyncState | None,
    historique_en_attente: bool,
) -> EtatCollectePdlEnum:
    """Summarize the per-PDL collection status, most blocking condition first.

    A PRM whose ``distributeur`` is still ``None`` was just created: the
    verification task that sets it (and chains into the backfill) has not run
    yet, which is not the same as being out of scope.
    """
    if not isinstance(pdl, PDLElectricite) or not enedis_sync_service.is_prm_identifier(
        pdl.pdl_identifier
    ):
        return EtatCollectePdlEnum.non_applicable
    if pdl.distributeur is not None and not enedis_sync_service.is_enedis_pdl(pdl):
        return EtatCollectePdlEnum.non_applicable
    if not consentement_actif:
        return EtatCollectePdlEnum.sans_consentement
    if pdl.distributeur is None:
        return EtatCollectePdlEnum.verification_distributeur_en_attente
    if state is not None and state.last_error is not None:
        return EtatCollectePdlEnum.en_echec
    if historique_en_attente:
        return EtatCollectePdlEnum.historique_en_attente
    if state is not None and state.last_success_at is not None:
        return EtatCollectePdlEnum.a_jour
    return EtatCollectePdlEnum.jamais_tentee


async def get_statut_collecte_pdl(
    db: AsyncSession, pdl: PDL
) -> StatutCollectePdlResponse:
    """Collection status of one PDL: synthesis, watermark row, latest reading."""
    # Refetch for polymorphism (distributor lives on the electricity subclass)
    pdl = await pdl_service.get_pdl(db, pdl.id)
    eligible = isinstance(pdl, PDLElectricite) and enedis_sync_service.is_enedis_pdl(
        pdl
    )
    consentement = await consentement_service.get_active_consentement_by_op_id(
        db, pdl.op_id, ConsentementProviderEnum.enedis
    )
    state = await enedis_sync_service.get_sync_state(db, pdl.id)
    historique_en_attente = await enedis_sync_service.is_backfill_pending(db, pdl.id)
    latest_dates = await pdl_service.get_latest_data_dates(db, [pdl])
    return StatutCollectePdlResponse(
        pdl_id=pdl.id,
        pdl_identifier=pdl.pdl_identifier,
        op_id=pdl.op_id,
        type_energie=pdl.energy_class,
        distributeur=getattr(pdl, "distributeur", None),
        etat=etat_collecte_pdl(
            pdl=pdl,
            consentement_actif=consentement is not None,
            state=state,
            historique_en_attente=historique_en_attente,
        ),
        est_eligible_enedis=eligible,
        consentement_enedis_actif=consentement is not None,
        collecte_simulee=get_enedis_sge_settings().mock_enabled,
        historique_en_attente=historique_en_attente,
        historique_complet_le=state.backfill_completed_at if state else None,
        derniere_tentative_le=state.last_attempt_at if state else None,
        dernier_succes_le=state.last_success_at if state else None,
        derniere_erreur=state.last_error if state else None,
        dernier_code_sge=state.last_sge_code if state else None,
        fenetre_debut=state.last_window_debut_date if state else None,
        fenetre_fin=state.last_window_fin_date if state else None,
        derniere_consommation_le=latest_dates.get(pdl.id),
    )
