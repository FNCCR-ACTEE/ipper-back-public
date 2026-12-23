from dataclasses import dataclass
from datetime import UTC, date, datetime
import re
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectin_polymorphic, selectinload

from app.constants.audit import ACTION_LINK, ACTION_UNLINK, ENTITY_PDL
from app.constants.energie import UNIT_TO_KWH_RATE, UNIT_TO_KWH_RATE_VERSION
from app.constants.pattern import ENERGY_TYPE_TO_FORMAT_PATTERN
from app.core.settings import get_enedis_sge_settings
from app.db.database_util import async_insert_and_commit, async_update_and_commit
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.pdl_deletion_motif import PDLDeletionMotifEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.exceptions.pdl import (
    PDLEnergyTypeMismatchError,
    PDLRattachementEclairageNonElectriciteError,
    PDLRattachementInchangeError,
    PDLUnitNonModifiableError,
)
from app.models.armoire_eclairage import ArmoireEclairage
from app.models.batiment import Batiment
from app.models.consommation_eau import ConsommationEau
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import (
    PDL,
    PDLRCURFU,
    DistributionPDL,
    PDLEau,
    PDLElectricite,
    PDLGazNaturel,
    PDLOffNetwork,
)
from app.models.site import Site
from app.schemas.energie import (
    FacteurConversionEnergieResponse,
    FacteursConversionEnergieResponse,
)
from app.schemas.pdl import (
    UNITS_BY_ENERGY_TYPE_FORCED,
    DistributionPDLRequest,
    PDLDeletionSummaryResponse,
    PDLDeletionSummarySiteResponse,
    PDLDonneesDeletionSummaryResponse,
    PDLDonneesTotalSchema,
    PDLEauCreate,
    PDLEauResponse,
    PDLEauUpdate,
    PDLElectriciteCreate,
    PDLElectriciteResponse,
    PDLElectriciteUpdate,
    PDLGazNaturelCreate,
    PDLGazNaturelResponse,
    PDLGazNaturelUpdate,
    PDLOffNetworkCreate,
    PDLOffNetworkResponse,
    PDLOffNetworkUpdate,
    PDLRattachementSummaryResponse,
    PDLRCURFUCreate,
    PDLRCURFUResponse,
    PDLRCURFUUpdate,
    RattachementArmoireEclairageRequest,
    RattachementPDLRequest,
    build_distribution_response,
)
from app.services.armoire_eclairage import (
    attach_new_armoire,
    build_armoire_response,
    detach_armoire,
    log_armoire_created,
    log_armoire_deleted,
    snapshot_armoire,
)
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_pdl_link_audit,
    log_update_audit,
)
from app.services.consentement import get_active_consentement_by_op_id
from app.services.consommation_eau import delete_annees as delete_annees_eau
from app.services.consommation_pdl import delete_consommations_pdl_by_pdl
from app.services.enedis_sync import (
    defer_pdl_backfill,
    defer_pdl_verification,
    is_prm_identifier,
)
from app.services.grdf_droit_acces import (
    defer_declarer_droit_pdl,
    get_active_grdf_consentement,
)
from app.services.livraison_pdl import delete_livraisons_by_pdl
from app.services.organisme_public import get_op_name_by_id


@dataclass
class PDLFilterCriteria:
    op_id: UUID | None = None
    site_id: UUID | None = None
    type_rattachement: TypeRattachementPDLEnum | None = None
    type_energie: EnergyTypeEnum | None = None
    types_rattachement: list[TypeRattachementPDLEnum] | None = None
    types_energie: list[EnergyTypeEnum] | None = None


async def get_latest_data_dates(
    db: AsyncSession, pdls: list[PDL]
) -> dict[UUID, datetime]:
    """Return the latest data date per PDL.

    Sources are mutually exclusive by PDL type: off-network PDLs use the latest
    livraison_pdl (exact day), network PDLs the latest consommation_pdl period,
    and water meters the latest consommation_eau year (reported on January 1st,
    the only precision water has). One aggregate query per source (no N+1);
    PDLs with no data are absent from the returned dict. The datetimes are
    timezone-aware (UTC) so they serialize as RFC 3339 ``date-time`` values
    (strict JSON Schema clients, such as MCP clients, reject a naive
    timestamp).
    """
    eau_ids = [p.id for p in pdls if p.energy_class == PDLClassEnum.eau]
    off_network_ids = [p.id for p in pdls if p.energy_class == PDLClassEnum.hors_reseau]
    network_ids = [
        p.id
        for p in pdls
        if p.energy_class not in (PDLClassEnum.eau, PDLClassEnum.hors_reseau)
    ]

    dates: dict[UUID, datetime] = {}

    if eau_ids:
        stmt = (
            select(ConsommationEau.pdl_id, func.max(ConsommationEau.annee))
            .where(ConsommationEau.pdl_id.in_(eau_ids))
            .group_by(ConsommationEau.pdl_id)
        )
        for pdl_id, derniere_annee in (await db.execute(stmt)).all():
            dates[pdl_id] = datetime(derniere_annee, 1, 1, tzinfo=UTC)

    if network_ids:
        # Encode (annee, mois) as annee * 100 + mois for a true tuple-max
        # (2026-01 > 2025-12). mois is DB-constrained to 1-12, so no overflow.
        period = ConsommationPDL.annee * 100 + ConsommationPDL.mois
        stmt = (
            select(ConsommationPDL.pdl_id, func.max(period))
            .where(ConsommationPDL.pdl_id.in_(network_ids))
            .group_by(ConsommationPDL.pdl_id)
        )
        for pdl_id, period_value in (await db.execute(stmt)).all():
            dates[pdl_id] = datetime(
                period_value // 100, period_value % 100, 1, tzinfo=UTC
            )

    if off_network_ids:
        stmt = (
            select(LivraisonPDL.pdl_id, func.max(LivraisonPDL.date_livraison))
            .where(LivraisonPDL.pdl_id.in_(off_network_ids))
            .group_by(LivraisonPDL.pdl_id)
        )
        for pdl_id, last_day in (await db.execute(stmt)).all():
            dates[pdl_id] = datetime(
                last_day.year, last_day.month, last_day.day, tzinfo=UTC
            )

    return dates


async def build_pdl_response(
    pdl: PDL,
    last_data_update: datetime | None = None,
) -> (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
):
    data_dict = {
        "id": pdl.id,
        "op_id": pdl.op_id,
        "last_data_update": last_data_update,
        "pdl_identifier": pdl.pdl_identifier,
        "custom_identifier": pdl.custom_identifier,
        "type_energie": pdl.type_energie,
        "unit": pdl.unit,
        "distribution": build_distribution_response(pdl),
        # Orphan = a sites/buildings PDL with no distribution_pdl row left (the
        # rows cascade away with their site / batiment). A public lighting PDL
        # never has a distribution, so it is never an orphan. Derived, never
        # stored.
        "est_orphelin": (
            pdl.type_rattachement == TypeRattachementPDLEnum.sites_batiments
            and not pdl.distribution
        ),
        "type_rattachement": pdl.type_rattachement,
        "armoire": build_armoire_response(pdl.armoire),
        "mandat_status": pdl.mandat_status,
        "distributeur": pdl.distributeur,
        "distributeur_verifie_at": pdl.distributeur_verifie_at,
        "position": pdl.position,
        "description": pdl.description,
        "contrat": {
            "identifiant": pdl.identifiant_contrat,
            "fournisseur": pdl.fournisseur,
            "date_debut": pdl.date_debut_contrat,
            "date_fin": pdl.date_fin_contrat,
        },
    }

    if isinstance(pdl, PDLElectricite):
        data_dict.update(
            {
                "marque_modele": pdl.marque_modele,
                "date_mise_en_service": pdl.date_mise_en_service,
                "est_communicant": pdl.est_communicant,
                "description_equipements": pdl.description_equipements,
            }
        )
        data_dict["contrat"].update(
            {
                "puissance_souscrite": pdl.puissance_souscrite,
                "tarif": pdl.tarif,
            }
        )
        return PDLElectriciteResponse.model_validate(data_dict)
    elif isinstance(pdl, PDLGazNaturel):
        data_dict.update(
            {
                "marque_modele": pdl.marque_modele,
                "date_mise_en_service": pdl.date_mise_en_service,
                "est_communicant": pdl.est_communicant,
                "frequence_releve": pdl.frequence_releve,
                "date_mes": pdl.date_mes,
                "matricule_compteur": pdl.matricule_compteur,
                "donnees_ct_synced_at": pdl.donnees_ct_synced_at,
            }
        )
        data_dict["contrat"].update(
            {
                "consommation_annuelle_reference": pdl.consommation_annuelle_reference,
                "profil_consommation": pdl.profil_consommation,
                "option_tarifaire": pdl.option_tarifaire,
            }
        )
        return PDLGazNaturelResponse.model_validate(data_dict)
    elif isinstance(pdl, PDLRCURFU):
        data_dict.update(
            {
                "marque_modele": pdl.marque_modele,
                "date_mise_en_service": pdl.date_mise_en_service,
            }
        )
        data_dict["contrat"].update(
            {
                "puissance_souscrite": pdl.puissance_souscrite,
                "prestataire_reseau": pdl.prestataire_reseau,
                "sous_station_associee": pdl.sous_station_associee,
            }
        )
        return PDLRCURFUResponse.model_validate(data_dict)
    elif isinstance(pdl, PDLEau):
        data_dict.update(
            {
                "distributeur_eau": pdl.distributeur_eau,
            }
        )
        return PDLEauResponse.model_validate(data_dict)
    elif isinstance(pdl, PDLOffNetwork):
        data_dict.update(
            {
                "volume_de_stockage": pdl.volume_de_stockage,
            }
        )
        return PDLOffNetworkResponse.model_validate(data_dict)
    else:
        raise ValueError(f"Unrecognized PDL variant: {pdl.__class__.__name__}")


def _pdl_query_options():
    return (
        selectinload(PDL.distribution).options(
            joinedload(DistributionPDL.site).selectinload(Site.batiments),
            joinedload(DistributionPDL.batiment).joinedload(Batiment.site),
        ),
        selectinload(PDL.armoire).selectinload(ArmoireEclairage.adresse_principale),
        selectin_polymorphic(
            PDL, [PDLElectricite, PDLGazNaturel, PDLRCURFU, PDLOffNetwork, PDLEau]
        ),
    )


async def get_pdls(
    db: AsyncSession, filters: PDLFilterCriteria
) -> list[PDLElectricite | PDLGazNaturel | PDLRCURFU | PDLOffNetwork | PDLEau | PDL]:
    stmt = select(PDL).options(*_pdl_query_options())

    if filters.site_id:
        # Single point of truth: any row of distribution_pdl targeting site X
        # qualifies (covers single-site, multi-site batiments, multi-site sites).
        stmt = stmt.where(
            PDL.distribution.any(DistributionPDL.site_id == filters.site_id)
        )
    if filters.op_id:
        stmt = stmt.where(PDL.op_id == filters.op_id)
    if filters.type_rattachement:
        stmt = stmt.where(PDL.type_rattachement == filters.type_rattachement)
    if filters.type_energie:
        stmt = stmt.where(PDL.type_energie == filters.type_energie)
    if filters.types_rattachement:
        stmt = stmt.where(PDL.type_rattachement.in_(filters.types_rattachement))
    if filters.types_energie:
        stmt = stmt.where(PDL.type_energie.in_(filters.types_energie))

    result = await db.execute(stmt)
    return list(result.scalars().unique().all())


async def get_pdl(
    db: AsyncSession, pdl_id: UUID
) -> PDLElectricite | PDLGazNaturel | PDLRCURFU | PDLOffNetwork | PDLEau | PDL | None:
    stmt = select(PDL).options(*_pdl_query_options()).where(PDL.id == pdl_id)

    result = await db.execute(stmt)
    pdl = result.scalars().unique().first()
    return pdl


def check_pdl_format(pdl_identifier: str, type_energie: EnergyTypeEnum) -> bool:
    pattern = ENERGY_TYPE_TO_FORMAT_PATTERN.get(type_energie)
    if pattern is None:
        return True
    return bool(re.match(pattern, pdl_identifier))


# Classes whose identifier is unique across the whole organism instead of
# their own energy class: two water meters of the same organism never share a
# number, even when another energy carries it too.
IDENTIFIER_UNIQUE_DANS_L_ORGANISME = frozenset({PDLClassEnum.eau})


async def get_conflicting_pdl_by_identifier(
    db: AsyncSession, pdl_identifier: str, energy_class: PDLClassEnum, op_id: str
) -> PDL | None:
    """The PDL of the organism already carrying this identifier, if any.

    Energy identifiers are scoped to their class (a PRM, a PCE and a fuel
    meter number are three separate namespaces), while a water meter number
    is unique across the whole organism. The rule is symmetric: an energy
    identifier is also refused as soon as a water meter of the organism holds
    it, so the outcome does not depend on which of the two was created first.

    Returns:
        The PDL holding the identifier, or None when it is free. Its
        ``energy_class`` names the energy holding it, which is the one to
        report to the caller (it is not necessarily the one asked for).
    """
    stmt = select(PDL).where(
        PDL.pdl_identifier == pdl_identifier,
        PDL.op_id == op_id,
    )
    if energy_class not in IDENTIFIER_UNIQUE_DANS_L_ORGANISME:
        stmt = stmt.where(
            PDL.energy_class.in_([energy_class, *IDENTIFIER_UNIQUE_DANS_L_ORGANISME])
        )
    result = await db.execute(stmt)
    return result.scalars().first()


ENERGY_CLASS_MAPPING = {
    PDLElectriciteCreate: PDLElectricite,
    PDLGazNaturelCreate: PDLGazNaturel,
    PDLRCURFUCreate: PDLRCURFU,
    PDLOffNetworkCreate: PDLOffNetwork,
    PDLEauCreate: PDLEau,
}


async def create_new_pdl(
    db: AsyncSession,
    payload: PDLElectriciteCreate
    | PDLGazNaturelCreate
    | PDLRCURFUCreate
    | PDLOffNetworkCreate
    | PDLEauCreate,
) -> PDLElectricite | PDLGazNaturel | PDLRCURFU | PDLOffNetwork | PDLEau | PDL:
    model = ENERGY_CLASS_MAPPING.get(payload.__class__)

    data = payload.model_dump()

    # Consent is meaningful for energies only: no distributor collects a
    # water meter, which therefore reads as "Non applicable" from creation.
    mandat_status = (
        MandateStatusEnum.not_applicable
        if model is PDLEau
        else MandateStatusEnum.pending
    )
    new_obj = model(mandat_status=mandat_status, **data)

    # The armoire of a public lighting PDL is created in the same
    # transaction as the PDL (an unknown address fails before any insert).
    armoire = None
    if payload.armoire is not None:
        armoire = await attach_new_armoire(db, new_obj, payload.armoire)

    obj = await async_insert_and_commit(db, new_obj)

    # Log audit
    await log_create_audit(
        entity_type=ENTITY_PDL,
        entity_id=obj.id,
        entity_name=obj.pdl_identifier or str(obj.id),
        new_values=extract_values(obj),
        op_id=str(obj.op_id) if obj.op_id else None,
        op_name=await get_op_name_by_id(db, str(obj.op_id) if obj.op_id else None),
    )
    if armoire is not None:
        await log_armoire_created(db, armoire, obj)

    # An electricity PDL is verified against Enedis asynchronously: the task
    # fills the computed ``distributeur``/``est_communicant`` fields and, when the
    # point is known to Enedis under an active consent, chains into the
    # full-history readings backfill.
    #
    # The readings backfill is also deferred explicitly when the PDL is
    # declared eligible (PRM identifier, active Enedis consent).
    # It is scheduled after the verification job so the computed
    # ``distributeur`` is usually set when it runs; ``sync_enedis_pdl``
    # re-checks the eligibility at execution time and no-ops otherwise, and
    # the per-PDL queueing lock makes both paths converge to a single sync.
    if isinstance(obj, PDLElectricite) and obj.op_id:
        op_id = str(obj.op_id)
        await defer_pdl_verification(obj.id, op_id)
        if await _is_declared_enedis_eligible(db, obj, op_id):
            await defer_pdl_backfill(
                obj.id,
                op_id,
                schedule_in_seconds=get_enedis_sge_settings().sync_defer_spacing_seconds,
            )

    # A gas PDL in kWh created under an active GRDF consent gets its ADICT
    # access right declared (the task re-checks the PCE format, the unit and
    # the consent). GRDF readings are kWh: a PDL in m3 is never collected.
    if (
        isinstance(obj, PDLGazNaturel)
        and obj.unit == EnergyStorageUnitEnum.kwh.value
        and obj.op_id
        and await get_active_grdf_consentement(db, str(obj.op_id)) is not None
    ):
        await defer_declarer_droit_pdl(obj.id)

    return obj


async def _is_declared_enedis_eligible(
    db: AsyncSession, pdl: PDLElectricite, op_id: str
) -> bool:
    """Whether a new electricity PDL is declared eligible for the Enedis
    readings backfill: PRM-shaped identifier and an active Enedis consent on
    its OP. ``distributeur`` is not checked (it is only computed by the
    verification task) and the declarative ``est_communicant`` flag does not
    gate the sync (SGE decides per point what it can serve)."""
    if not is_prm_identifier(pdl.pdl_identifier):
        return False
    consent = await get_active_consentement_by_op_id(
        db, op_id, ConsentementProviderEnum.enedis
    )
    return consent is not None


async def update_pdl(
    db: AsyncSession,
    pdl: PDLElectricite | PDLGazNaturel | PDLRCURFU | PDLOffNetwork | PDLEau,
    payload: PDLElectriciteUpdate
    | PDLGazNaturelUpdate
    | PDLRCURFUUpdate
    | PDLOffNetworkUpdate
    | PDLEauUpdate,
) -> PDLElectricite | PDLGazNaturel | PDLRCURFU | PDLOffNetwork | PDLEau:
    if str(payload.type_energie) != str(pdl.type_energie):
        raise PDLEnergyTypeMismatchError(
            type_energie=str(payload.type_energie),
            existing_type_energie=str(pdl.type_energie),
        )

    # The unit is fixed at creation: consumptions are never converted, so a
    # new unit would relabel the existing quantities. Forced-unit energy types
    # are skipped, the schema sets their unit itself on every update.
    if (
        payload.unit is not None
        and payload.type_energie not in UNITS_BY_ENERGY_TYPE_FORCED
        and str(payload.unit) != str(pdl.unit)
    ):
        raise PDLUnitNonModifiableError(
            unit=str(payload.unit), existing_unit=str(pdl.unit)
        )

    data = payload.model_dump(exclude_unset=True)
    data.pop("unit", None)

    # Capture changes
    old_values, new_values = capture_changes(pdl, data)

    obj = await async_update_and_commit(db, pdl, data)

    # Log audit
    await log_update_audit(
        entity_type=ENTITY_PDL,
        entity_id=obj.id,
        entity_name=obj.pdl_identifier or str(obj.id),
        old_values=old_values,
        new_values=new_values,
        op_id=str(obj.op_id) if obj.op_id else None,
        op_name=await get_op_name_by_id(db, str(obj.op_id) if obj.op_id else None),
    )

    return obj


async def _count_pdl_data(db: AsyncSession, pdl_id: UUID) -> tuple[int, int, int]:
    """Return (consommations, livraisons, consommations d'eau) row counts."""
    consommations_count = await db.scalar(
        select(func.count())
        .select_from(ConsommationPDL)
        .where(ConsommationPDL.pdl_id == pdl_id)
    )
    livraisons_count = await db.scalar(
        select(func.count())
        .select_from(LivraisonPDL)
        .where(LivraisonPDL.pdl_id == pdl_id)
    )
    eau_count = await db.scalar(
        select(func.count())
        .select_from(ConsommationEau)
        .where(ConsommationEau.pdl_id == pdl_id)
    )
    return consommations_count or 0, livraisons_count or 0, eau_count or 0


async def get_pdl_deletion_summary(
    db: AsyncSession, pdl: PDL
) -> PDLDeletionSummaryResponse:
    """Build the pre-deletion recap: attached sites (deduplicated across
    distribution rows in batiments mode) and data volumes deleted by cascade."""
    sites_result = await db.execute(
        select(Site.id, Site.nom)
        .join(DistributionPDL, DistributionPDL.site_id == Site.id)
        .where(DistributionPDL.pdl_id == pdl.id)
        .distinct()
        .order_by(Site.nom)
    )
    consommations_count, livraisons_count, eau_count = await _count_pdl_data(db, pdl.id)

    return PDLDeletionSummaryResponse(
        pdl_id=pdl.id,
        pdl_identifier=pdl.pdl_identifier,
        sites=[
            PDLDeletionSummarySiteResponse(id=site_id, nom=nom)
            for site_id, nom in sites_result.all()
        ],
        consommations_count=consommations_count,
        livraisons_count=livraisons_count,
        consommations_eau_count=eau_count,
    )


async def get_pdl_rattachement_summary(
    db: AsyncSession, pdl: PDL
) -> PDLRattachementSummaryResponse:
    """Recap of what ``change_rattachement`` would remove, nothing modified.

    ``pdl`` must come from :func:`get_pdl` (distribution and armoire loaded).
    The target is the other attachment type; a non-electricity PDL cannot
    switch to public lighting, refused here as by the change itself.
    """
    actuel = TypeRattachementPDLEnum(pdl.type_rattachement)
    if actuel == TypeRattachementPDLEnum.sites_batiments:
        if pdl.energy_class != PDLClassEnum.electricite:
            raise PDLRattachementEclairageNonElectriciteError(
                pdl.id, str(pdl.type_energie)
            )
        cible = TypeRattachementPDLEnum.armoire_eclairage
    else:
        cible = TypeRattachementPDLEnum.sites_batiments
    consommations_count, livraisons_count, _eau_count = await _count_pdl_data(
        db, pdl.id
    )
    return PDLRattachementSummaryResponse(
        pdl_id=pdl.id,
        pdl_identifier=pdl.pdl_identifier,
        type_rattachement=actuel,
        type_rattachement_cible=cible,
        repartition_perdue=build_distribution_response(pdl),
        armoire_perdue=build_armoire_response(pdl.armoire),
        consommations_count=consommations_count,
        livraisons_count=livraisons_count,
    )


def _first_of_month(day: date | None) -> date | None:
    return day.replace(day=1) if day else None


async def get_pdl_donnees_deletion_summary(
    db: AsyncSession, pdl: PDL
) -> PDLDonneesDeletionSummaryResponse:
    """Recap of what ``delete_pdl_donnees`` removes, the PDL itself being kept.

    Off-network PDL: every delivery. Water meter: every entered year. Network
    PDL: the manual monthly rows only, the rule of
    ``delete_consommations_pdl_by_pdl`` (a row holding a telemetered value is
    kept, manual correction included).
    """
    if pdl.energy_class == PDLClassEnum.eau:
        scope = (ConsommationEau.pdl_id == pdl.id,)
        # A year is the only precision water has: its first day stands in.
        day = func.make_date(ConsommationEau.annee, 1, 1)
        total = await db.scalar(select(func.sum(ConsommationEau.volume)).where(*scope))
        totals = [(pdl.unit, total)] if total is not None else []
        kept = 0
    elif pdl.energy_class == PDLClassEnum.hors_reseau:
        scope = (LivraisonPDL.pdl_id == pdl.id,)
        day = LivraisonPDL.date_livraison
        # A delivery may be entered in another unit than the PDL's
        totals = (
            await db.execute(
                select(LivraisonPDL.unit, func.sum(LivraisonPDL.quantite_livree))
                .where(*scope)
                .group_by(LivraisonPDL.unit)
                .order_by(LivraisonPDL.unit)
            )
        ).all()
        kept = 0
    else:
        scope = (
            ConsommationPDL.pdl_id == pdl.id,
            ConsommationPDL.consommation_api.is_(None),
        )
        day = func.make_date(ConsommationPDL.annee, ConsommationPDL.mois, 1)
        total = await db.scalar(
            select(func.sum(ConsommationPDL.consommation)).where(*scope)
        )
        # Every month of a network PDL is in the PDL's unit
        totals = [(pdl.unit, total)] if total is not None else []
        kept = await db.scalar(
            select(func.count())
            .select_from(ConsommationPDL)
            .where(
                ConsommationPDL.pdl_id == pdl.id,
                ConsommationPDL.consommation_api.is_not(None),
            )
        )
    count, first, last = (
        await db.execute(
            select(func.count(), func.min(day), func.max(day)).where(*scope)
        )
    ).one()
    totaux = [
        PDLDonneesTotalSchema(unite=unite, quantite=round(float(quantite), 2))
        for unite, quantite in totals
    ]
    return PDLDonneesDeletionSummaryResponse(
        pdl_id=pdl.id,
        pdl_identifier=pdl.pdl_identifier,
        classe=pdl.energy_class,
        nombre_lignes_supprimables=count,
        nombre_lignes_telerelevees_conservees=kept or 0,
        premier_mois=_first_of_month(first),
        dernier_mois=_first_of_month(last),
        totaux=totaux,
    )


async def delete_pdl_donnees(db: AsyncSession, pdl: PDL) -> int:
    """Delete a PDL's data, keeping the PDL: its deliveries when off-network,
    every entered year for a water meter, its manual monthly consumptions
    otherwise. Returns the deleted row count."""
    if pdl.energy_class == PDLClassEnum.hors_reseau:
        return await delete_livraisons_by_pdl(db, pdl.id)
    if pdl.energy_class == PDLClassEnum.eau:
        stmt = select(ConsommationEau.annee).where(ConsommationEau.pdl_id == pdl.id)
        annees = list((await db.execute(stmt)).scalars().all())
        return await delete_annees_eau(db, pdl.id, annees)
    return await delete_consommations_pdl_by_pdl(db, pdl.id)


async def delete_pdl(
    db: AsyncSession,
    pdl: PDL,
    motif: PDLDeletionMotifEnum | None = None,
):
    # Capture identifying fields before the row is deleted (for audit denormalization)
    pdl_id = pdl.id
    pdl_name = pdl.pdl_identifier or str(pdl.id)
    op_id = str(pdl.op_id) if pdl.op_id else None
    op_name = await get_op_name_by_id(db, op_id)

    # Snapshot distribution rows as plain data before the DB cascade wipes them
    # (the ORM instances expire on commit and could no longer be refreshed).
    existing_result = await db.execute(
        select(DistributionPDL).where(DistributionPDL.pdl_id == pdl_id)
    )
    distribution_rows = [
        {
            "site_id": row.site_id,
            "batiment_id": row.batiment_id,
            "percentage": row.percentage,
        }
        for row in existing_result.scalars().all()
    ]
    site_names: dict[UUID, str | None] = {}
    if distribution_rows:
        site_ids = {row["site_id"] for row in distribution_rows}
        site_name_result = await db.execute(
            select(Site.id, Site.nom).where(Site.id.in_(site_ids))
        )
        site_names = dict(site_name_result.all())

    consommations_count, livraisons_count, eau_count = await _count_pdl_data(db, pdl_id)

    old_values = extract_values(pdl)
    if motif:
        old_values["motif"] = motif.value
    old_values["distribution_pdls"] = [
        {
            "site_id": str(row["site_id"]),
            "site_name": site_names.get(row["site_id"]),
            "batiment_id": str(row["batiment_id"]) if row["batiment_id"] else None,
            "percentage": row["percentage"],
        }
        for row in distribution_rows
    ]
    old_values["consommations_count"] = consommations_count
    old_values["livraisons_count"] = livraisons_count
    old_values["consommations_eau_count"] = eau_count

    # The armoire is no longer used once its only PDL is gone: deleted in
    # the same transaction (pdl.armoire_id is only a SET NULL reference).
    armoire = await db.get(ArmoireEclairage, pdl.armoire_id) if pdl.armoire_id else None
    armoire_snapshot = snapshot_armoire(armoire) if armoire is not None else None

    stmt = delete(PDL).where(PDL.id == pdl_id)

    result = await db.execute(stmt)
    armoire_deleted = False
    if armoire is not None:
        still_used = await db.scalar(
            select(func.count()).select_from(PDL).where(PDL.armoire_id == armoire.id)
        )
        if not still_used:
            await db.delete(armoire)
            armoire_deleted = True
    await db.commit()

    # Log audit (never blocks the deletion)
    if result.rowcount == 1:
        await log_delete_audit(
            entity_type=ENTITY_PDL,
            entity_id=pdl_id,
            entity_name=pdl_name,
            old_values=old_values,
            op_id=op_id,
            op_name=op_name,
        )
        # One UNLINK per dissociated distribution row so each site's history
        # traces the detachment (same pattern as apply_distribution_pdl).
        for row in distribution_rows:
            await log_pdl_link_audit(
                action=ACTION_UNLINK,
                site_id=row["site_id"],
                pdl_id=pdl_id,
                pdl_identifier=pdl_name,
                batiment_id=row["batiment_id"],
                op_id=op_id,
                op_name=op_name,
                site_name=site_names.get(row["site_id"]),
            )
        if armoire_deleted and armoire_snapshot is not None:
            await log_armoire_deleted(db, *armoire_snapshot, pdl=pdl)

    return result.rowcount == 1


async def _replace_distribution_rows(
    db: AsyncSession,
    pdl: PDL,
    distribution: DistributionPDLRequest,
) -> tuple[dict[tuple, float], dict[tuple, float]]:
    """Replace ``distribution_pdl`` rows for ``pdl`` (not committed).

    Wipes any existing rows and inserts the new ones — both modes share the
    same table so a single DELETE covers a mode switch. ``site_id`` is taken
    directly from each ``DistributionPDLSiteItemRequest`` (the parent in
    batiments mode is the explicit site declared in the payload).

    Returns the old and new distributions keyed by (site_id, batiment_id) ->
    percentage, for ``_log_distribution_changes``.
    """
    existing_result = await db.execute(
        select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
    )
    old_dist: dict[tuple, float] = {
        (row.site_id, row.batiment_id): row.percentage
        for row in existing_result.scalars().all()
    }

    await db.execute(delete(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id))

    new_dist: dict[tuple, float] = {}
    for site_item in distribution.items:
        if site_item.percentage is not None:
            db.add(
                DistributionPDL(
                    pdl_id=pdl.id,
                    site_id=site_item.site_id,
                    batiment_id=None,
                    percentage=site_item.percentage,
                )
            )
            new_dist[(site_item.site_id, None)] = site_item.percentage
        else:
            for bat in site_item.batiments:
                db.add(
                    DistributionPDL(
                        pdl_id=pdl.id,
                        site_id=site_item.site_id,
                        batiment_id=bat.batiment_id,
                        percentage=bat.percentage,
                    )
                )
                new_dist[(site_item.site_id, bat.batiment_id)] = bat.percentage

    return old_dist, new_dist


async def _log_distribution_changes(
    db: AsyncSession,
    pdl: PDL,
    old_dist: dict[tuple, float],
    new_dist: dict[tuple, float],
) -> None:
    """Audit a committed distribution change: LINK/UNLINK per attachment
    gained or lost, UPDATE per kept attachment whose percentage changed."""
    old_rows = set(old_dist)
    new_rows = set(new_dist)
    # Attachments kept on both sides whose percentage changed
    repartition_changes = {
        key for key in old_rows & new_rows if old_dist[key] != new_dist[key]
    }

    # Resolve denormalized names once for all LINK/UNLINK events
    op_id = str(pdl.op_id) if pdl.op_id else None
    op_name = await get_op_name_by_id(db, op_id)
    changed_site_ids = {site_id for site_id, _ in (new_rows ^ old_rows)}
    site_names: dict[UUID, str | None] = {}
    if changed_site_ids:
        site_name_result = await db.execute(
            select(Site.id, Site.nom).where(Site.id.in_(changed_site_ids))
        )
        site_names = dict(site_name_result.all())

    # Emit LINK/UNLINK audit events after commit (audit never blocks business logic)
    for site_id, batiment_id in new_rows - old_rows:
        await log_pdl_link_audit(
            action=ACTION_LINK,
            site_id=site_id,
            pdl_id=pdl.id,
            pdl_identifier=pdl.pdl_identifier,
            batiment_id=batiment_id,
            op_id=op_id,
            op_name=op_name,
            site_name=site_names.get(site_id),
        )
    for site_id, batiment_id in old_rows - new_rows:
        await log_pdl_link_audit(
            action=ACTION_UNLINK,
            site_id=site_id,
            pdl_id=pdl.id,
            pdl_identifier=pdl.pdl_identifier,
            batiment_id=batiment_id,
            op_id=op_id,
            op_name=op_name,
            site_name=site_names.get(site_id),
        )

    # Percentage changes on kept attachments: a PDL-own UPDATE (no parent, so it
    # is surfaced via the link-window filter in get_activities_by_site, not the
    # parent filter — avoids double-counting).
    for key in repartition_changes:
        await log_update_audit(
            entity_type=ENTITY_PDL,
            entity_id=pdl.id,
            entity_name=pdl.pdl_identifier,
            old_values={"percentage": old_dist[key]},
            new_values={"percentage": new_dist[key]},
            op_id=op_id,
            op_name=op_name,
        )


async def apply_distribution_pdl(
    db: AsyncSession,
    pdl: PDL,
    distribution: DistributionPDLRequest,
) -> None:
    """Replace ``distribution_pdl`` rows for ``pdl`` with the new payload,
    commit, then audit the LINK/UNLINK/UPDATE changes."""
    old_dist, new_dist = await _replace_distribution_rows(db, pdl, distribution)

    await db.commit()
    # The session keeps instances alive across commits (expire_on_commit=False)
    # and the rows above were inserted by pdl_id, so the in-memory
    # ``pdl.distribution`` collection is stale. Expire it so the next load
    # (``get_pdl`` → selectinload) reflects the new rows: ``est_orphelin`` and
    # the distribution response are derived from it.
    db.expire(pdl, ["distribution"])

    await _log_distribution_changes(db, pdl, old_dist, new_dist)


async def change_rattachement(
    db: AsyncSession,
    pdl: PDL,
    payload: RattachementPDLRequest,
) -> None:
    """Switch a PDL between sites/buildings and public lighting.

    One transaction: to public lighting, the distribution is deleted and the
    optional armoire created; to sites/buildings, the armoire is deleted and
    the new distribution inserted. The loss is final (switching back restores
    nothing). Consumptions, deliveries, consent and PDL data are untouched.
    The audit (UNLINK/LINK per site, armoire CREATE/DELETE, PDL UPDATE of the
    attachment type) is logged once committed.
    """
    ancien_type = TypeRattachementPDLEnum(pdl.type_rattachement)
    if payload.type == ancien_type:
        raise PDLRattachementInchangeError(pdl.id, ancien_type.label)

    armoire_creee = None
    armoire_supprimee = None
    if isinstance(payload, RattachementArmoireEclairageRequest):
        if pdl.energy_class != PDLClassEnum.electricite:
            raise PDLRattachementEclairageNonElectriciteError(
                pdl.id, str(pdl.type_energie)
            )
        old_dist, new_dist = await _replace_distribution_rows(
            db, pdl, DistributionPDLRequest(items=[])
        )
        if payload.armoire is not None:
            armoire_creee = await attach_new_armoire(db, pdl, payload.armoire)
    else:
        armoire = (
            await db.get(ArmoireEclairage, pdl.armoire_id) if pdl.armoire_id else None
        )
        armoire_supprimee = snapshot_armoire(armoire) if armoire is not None else None
        if await detach_armoire(db, pdl) is None:
            armoire_supprimee = None
        old_dist, new_dist = await _replace_distribution_rows(
            db, pdl, payload.distribution
        )

    pdl.type_rattachement = payload.type.value
    await db.commit()
    db.expire(pdl, ["distribution", "armoire"])

    op_id = str(pdl.op_id) if pdl.op_id else None
    await log_update_audit(
        entity_type=ENTITY_PDL,
        entity_id=pdl.id,
        entity_name=pdl.pdl_identifier or str(pdl.id),
        old_values={"type_rattachement": ancien_type.value},
        new_values={"type_rattachement": payload.type.value},
        op_id=op_id,
        op_name=await get_op_name_by_id(db, op_id),
    )
    await _log_distribution_changes(db, pdl, old_dist, new_dist)
    if armoire_creee is not None:
        await log_armoire_created(db, armoire_creee, pdl)
    if armoire_supprimee is not None:
        await log_armoire_deleted(db, *armoire_supprimee, pdl=pdl)


async def get_pdl_and_op_id(db: AsyncSession, pdl_id: UUID) -> tuple[PDL, str] | None:
    stmt = select(PDL, PDL.op_id).where(PDL.id == pdl_id)

    result = await db.execute(stmt)
    try:
        pdl, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return pdl, op_id


UNIT_TO_KWH_RATE_SOURCE = (
    "Arrêté du 10 avril 2020, annexe I, version en vigueur au 1er février 2024 — "
    "https://www.legifrance.gouv.fr/loda/article_lc/LEGIARTI000048547886"
)


def list_energy_conversion_rates() -> FacteursConversionEnergieResponse:
    """Referentiel of the final-energy conversion rates: one line per
    (energy, unit) pair of ``UNIT_TO_KWH_RATE``, with the decree version.

    Static list derived from the constant: no database access, the same
    table drives every ``quantiteKwh`` of the API, so a client can display
    or recompute a conversion without duplicating the rates.
    """
    items = [
        FacteurConversionEnergieResponse(type_energie=energie, unit=unit, facteur=rate)
        for (energie, unit), rate in UNIT_TO_KWH_RATE.items()
    ]
    return FacteursConversionEnergieResponse(
        items=items,
        total=len(items),
        version=UNIT_TO_KWH_RATE_VERSION,
        source=UNIT_TO_KWH_RATE_SOURCE,
    )
