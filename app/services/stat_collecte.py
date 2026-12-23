"""Automatic consumption-collection statistics for the partner sub-API
(``GET /partner/v1/stats/collecte``)."""

from collections import defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy import Date, and_, cast, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_CONSOMMATION_PDL, SYSTEM_ACTOR_ENEDIS
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.models import AuditActivity, ConsentementCollecte, PDLSyncState
from app.models.pdl import PDLElectricite
from app.schemas.stat_collecte import (
    PartnerStatsCollecteResponse,
    StatsConsentementMoisSchema,
    StatsConsentementsProviderSchema,
    StatsEchecCollecteSchema,
    StatsPdlElectriciteSchema,
    StatsRelevesSemaineSchema,
)
from app.services.enedis_sync import (
    DISTRIBUTEUR_ENEDIS,
    prm_electricity_pdl_predicate,
)
from app.services.stat_activite import heure_paris
from app.utils.stat_periode import STATS_TIMEZONE, today_paris


SEMAINES = 26
CODE_INCONNU = "inconnu"
_ACTIF = ConsentementCollecteStatutEnum.active.value
_REVOQUE = ConsentementCollecteStatutEnum.revoked.value
_ENEDIS = ConsentementProviderEnum.enedis.value


async def _consentements(db: AsyncSession) -> list[StatsConsentementsProviderSchema]:
    actif = ConsentementCollecte.status == _ACTIF
    compteurs = {
        provider: valeurs
        for provider, *valeurs in (
            await db.execute(
                select(
                    ConsentementCollecte.provider,
                    func.count().filter(actif),
                    func.count().filter(ConsentementCollecte.status == _REVOQUE),
                    func.count(ConsentementCollecte.op_id.distinct()).filter(actif),
                ).group_by(ConsentementCollecte.provider)
            )
        ).all()
    }
    mois = func.to_char(heure_paris(ConsentementCollecte.granted_at), "YYYY-MM")
    par_mois: dict[str, list[StatsConsentementMoisSchema]] = defaultdict(list)
    for provider, libelle, accordes in (
        await db.execute(
            select(ConsentementCollecte.provider, mois, func.count())
            .group_by(ConsentementCollecte.provider, mois)
            .order_by(ConsentementCollecte.provider, mois)
        )
    ).all():
        par_mois[provider].append(
            StatsConsentementMoisSchema(mois=libelle, accordes=accordes)
        )
    consentements = []
    for provider in ConsentementProviderEnum:
        actifs, revoques, organismes = compteurs.get(provider.value, (0, 0, 0))
        consentements.append(
            StatsConsentementsProviderSchema(
                provider=provider.value,
                actifs=actifs,
                revoques=revoques,
                organismes=organismes,
                par_mois=par_mois[provider.value],
            )
        )
    return consentements


def _couvert():
    """Electricity PDL the collection should reach: valid PRM, Enedis network,
    active Enedis consent of its OP."""
    reconnu = and_(
        prm_electricity_pdl_predicate(),
        PDLElectricite.distributeur == DISTRIBUTEUR_ENEDIS,
    )
    consentement_actif = exists().where(
        ConsentementCollecte.op_id == PDLElectricite.op_id,
        ConsentementCollecte.provider == _ENEDIS,
        ConsentementCollecte.status == _ACTIF,
    )
    return reconnu, consentement_actif


async def _pdl_electricite(db: AsyncSession) -> StatsPdlElectriciteSchema:
    prm = prm_electricity_pdl_predicate()
    reconnu, consentement_actif = _couvert()
    etat = (
        PDLSyncState.pdl_id == PDLElectricite.id,
        PDLSyncState.provider == _ENEDIS,
    )
    synchronise = exists().where(
        *etat,
        PDLSyncState.last_success_at.is_not(None),
        PDLSyncState.last_error.is_(None),
    )
    historique = exists().where(*etat, PDLSyncState.backfill_completed_at.is_not(None))
    couvert = (reconnu, consentement_actif)
    row = (
        await db.execute(
            select(
                func.count().label("total"),
                func.count().filter(prm).label("avec_prm"),
                func.count().filter(reconnu).label("reconnus_enedis"),
                func.count().filter(*couvert).label("couverts_consentement"),
                func.count().filter(*couvert, synchronise).label("synchronises"),
                func.count()
                .filter(*couvert, synchronise, historique)
                .label("historique_complet"),
            ).select_from(PDLElectricite)
        )
    ).one()
    return StatsPdlElectriciteSchema(**row._asdict())


async def _echecs(db: AsyncSession) -> list[StatsEchecCollecteSchema]:
    # Same perimeter as the funnel's covered PDLs: a sync state left behind by
    # a revoked consent or a PDL off the Enedis network is not a current failure.
    code = func.coalesce(PDLSyncState.last_sge_code, CODE_INCONNU)
    rows = (
        await db.execute(
            select(code, func.count())
            .join(PDLElectricite, PDLElectricite.id == PDLSyncState.pdl_id)
            .where(
                PDLSyncState.provider == _ENEDIS,
                PDLSyncState.last_error.is_not(None),
                *_couvert(),
            )
            .group_by(code)
            .order_by(func.count().desc(), code)
        )
    ).all()
    return [StatsEchecCollecteSchema(code=c, pdls=n) for c, n in rows]


async def _releves_par_semaine(db: AsyncSession) -> list[StatsRelevesSemaineSchema]:
    aujourd_hui = today_paris()
    lundi = aujourd_hui - timedelta(days=aujourd_hui.weekday())
    premier_lundi = lundi - timedelta(weeks=SEMAINES - 1)
    depuis = datetime.combine(premier_lundi, time.min, tzinfo=STATS_TIMEZONE)
    semaine = cast(func.date_trunc("week", heure_paris(AuditActivity.created_at)), Date)
    compteurs = dict(
        (
            await db.execute(
                select(semaine, func.count())
                .where(
                    AuditActivity.user_id.is_(None),
                    AuditActivity.user_name == SYSTEM_ACTOR_ENEDIS,
                    AuditActivity.entity_type == ENTITY_CONSOMMATION_PDL,
                    AuditActivity.created_at >= depuis,
                )
                .group_by(semaine)
            )
        ).all()
    )
    semaines = (premier_lundi + timedelta(weeks=i) for i in range(SEMAINES))
    return [
        StatsRelevesSemaineSchema(semaine=s, releves=compteurs.get(s, 0))
        for s in semaines
    ]


async def get_partner_stats_collecte(db: AsyncSession) -> PartnerStatsCollecteResponse:
    """Consents, electricity PDL collection chain, failures and weekly volume."""
    return PartnerStatsCollecteResponse(
        date_calcul=datetime.now(STATS_TIMEZONE),
        consentements=await _consentements(db),
        pdl_electricite=await _pdl_electricite(db),
        echecs=await _echecs(db),
        releves_par_semaine=await _releves_par_semaine(db),
    )
