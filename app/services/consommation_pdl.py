"""Service layer for ConsommationPDL operations.

Handles business logic for creating, reading, updating, and deleting
monthly consumption records for network PDLs (electricity, natural gas,
RCU/RFU).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import logging
from uuid import UUID

from sqlalchemy import Numeric, and_, case, cast, delete, func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import (
    ENTITY_CONSOMMATION_PDL,
    SYSTEM_ACTOR_ENEDIS,
)
from app.constants.date import FRENCH_MONTHS
from app.constants.energie import kwh_rate
from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES
from app.enums.agregation_annuelle_statut import ConsommationAgregationStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.consommation_motif import ConsommationMotifEnum
from app.enums.consommation_source import ConsommationSourceEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.periodicite_consommation import PeriodiciteConsommationEnum
from app.enums.saisie_masse import (
    ConsommationCorrectionActionEnum,
    SaisieMasseStatutEnum,
)
from app.exceptions.consommation_pdl import (
    ConsommationPDLApiNonSupprimableError,
    ConsommationPDLDuplicateError,
    ConsommationPDLMoisInvalideError,
    ConsommationPDLMotifRequisError,
    ConsommationPDLSourceInvalideError,
)
from app.exceptions.pdl import PDLNotFoundError, PDLNotNetworkError
from app.models.consommation_pdl import ConsommationPDL
from app.models.pdl import PDL
from app.ressources.string import (
    CONSOMMATION_PDL_CORRECTION_MANUELLE_AUTO,
    SAISIE_MASSE_MOIS_DEJA_SAISI,
    SAISIE_MASSE_MOIS_EN_DOUBLE,
    SAISIE_MASSE_MOIS_TELERELEVE,
)
from app.schemas.ajustement_climatique import AjustementSchema
from app.schemas.consommation_pdl import (
    ConsommationMensuelleProrateeSchema,
    ConsommationPDLArbitrageRequest,
    ConsommationPDLCorrectionRequest,
    ConsommationPDLCreate,
    ConsommationPDLKPIResponse,
    ConsommationPDLManualInput,
    ConsommationPDLReplace,
    ConsommationPDLResponse,
    ConsommationPDLUpdate,
    ConsommationsPDLSaisieMasseRequest,
    KPIConflitMoisSchema,
    KPIConflitsSchema,
    KPICouvertureMoisSchema,
    PDLAgregationsAnnuellesResponse,
    PDLConsommationsMensuellesResponse,
)
from app.schemas.pdl_agregation import ConsommationAgregationAnnuelleSchema
from app.schemas.pdl_kpi import (
    KPIAnneeCouranteSchema,
    KPICouvertureSchema,
    KPIDernierReleveSchema,
)
from app.schemas.saisie_masse import (
    SaisieMasseItemResponse,
    SaisieMasseRecapitulatifResponse,
)
from app.schemas.user import UserResponse
from app.services import ajustement_climatique as ajustement_service
from app.services.ajustement_climatique import FacteurIndex, Periode, periode_de
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_update_audit,
    pdl_parent_audit_kwargs,
)
from app.services.distribution_pdl import get_pdls_of_site, taux_affectation
from app.services.organisme_public import get_op_name_by_id
from app.services.saisie_masse import (
    build_recapitulatif,
    confirmed,
    items_to_create,
    raise_if_invalid,
)
from app.services.site_climat import queue_pdl_sites_climat_refresh
from app.utils.user import user_display_name


logger = logging.getLogger(__name__)


def _appliquer_ajustement(
    facteurs: FacteurIndex | None, valeur: float | None, periode: Periode
) -> tuple[float | None, AjustementSchema | None]:
    """Adjusted value and block of one period, ``(None, None)`` when no
    factor index is given."""
    if facteurs is None:
        return None, None
    return facteurs.appliquer(valeur, periode), facteurs.ajustement(periode)


# Network PDL classes that allow consumption records
NETWORK_PDL_CLASSES = {
    PDLClassEnum.electricite,
    PDLClassEnum.gaz_naturel,
    PDLClassEnum.rcu_rfu,
}

# Effective consumption value used by KPIs and aggregates.
# Priority rule: the user-selected source (source_retenue) wins; without a
# selection, the manual value takes precedence over the API value.
CONSOMMATION_EFFECTIVE_SQL = case(
    (
        ConsommationPDL.source_retenue == ConsommationSourceEnum.api.value,
        ConsommationPDL.consommation_api,
    ),
    (
        ConsommationPDL.source_retenue == ConsommationSourceEnum.manuelle.value,
        ConsommationPDL.consommation,
    ),
    else_=func.coalesce(ConsommationPDL.consommation, ConsommationPDL.consommation_api),
)

# Mirror of the au_moins_une_valeur check constraint (every stored row holds
# a manual or an API value), kept explicit in the KPI queries
A_UNE_VALEUR_SQL = or_(
    ConsommationPDL.consommation.is_not(None),
    ConsommationPDL.consommation_api.is_not(None),
)

# Unresolved manual/API conflict — SQL mirror of the derived 'conflit'
# statut: both values present, differing once rounded to 2 decimals, and no
# source selected. PG's 2-arg round() requires a numeric operand.
CONFLIT_SQL = and_(
    ConsommationPDL.consommation.is_not(None),
    ConsommationPDL.consommation_api.is_not(None),
    func.round(cast(ConsommationPDL.consommation, Numeric), 2)
    != func.round(cast(ConsommationPDL.consommation_api, Numeric), 2),
    ConsommationPDL.source_retenue.is_(None),
)


def compute_consommation_effective(consommation: ConsommationPDL) -> float | None:
    """Python mirror of CONSOMMATION_EFFECTIVE_SQL for a single row.

    Returns the API value when source_retenue is 'api', the manual value
    when it is 'manuelle', and otherwise the manual value with the API
    value as fallback (manual entry takes precedence by default). A row
    without any value (cannot exist in DB, defensive) yields None.
    """
    if consommation.source_retenue == ConsommationSourceEnum.api.value:
        return consommation.consommation_api
    if consommation.source_retenue == ConsommationSourceEnum.manuelle.value:
        return consommation.consommation
    if consommation.consommation is not None:
        return consommation.consommation
    return consommation.consommation_api


def _is_conflict_row(consommation: ConsommationPDL) -> bool:
    """Python mirror of CONFLIT_SQL for a single consumption row.

    A row is in conflict when both the manual and API values are present,
    differ once rounded to 2 decimals, and no source has been selected yet.
    """
    return (
        consommation.consommation is not None
        and consommation.consommation_api is not None
        and round(consommation.consommation, 2)
        != round(consommation.consommation_api, 2)
        and consommation.source_retenue is None
    )


def compute_consommation_statut(
    consommation: ConsommationPDL,
) -> ConsommationStatutEnum:
    """Python mirror of ``ConsommationPDLResponse.statut`` for a single row.

    An unresolved manual/API conflict wins; otherwise the status reflects the
    effective source: ``api`` when selected or the only value available,
    ``correction_manuelle`` when the manual value was selected over an
    existing API value, ``manuelle`` otherwise. Kept in sync with the schema
    computed field (a unit test locks the parity).
    """
    if _is_conflict_row(consommation):
        return ConsommationStatutEnum.conflit
    if consommation.source_retenue == ConsommationSourceEnum.api.value or (
        consommation.source_retenue is None and consommation.consommation is None
    ):
        return ConsommationStatutEnum.api
    if (
        consommation.source_retenue == ConsommationSourceEnum.manuelle.value
        and consommation.consommation_api is not None
    ):
        return ConsommationStatutEnum.correction_manuelle
    return ConsommationStatutEnum.manuelle


def _libelle_periode(row: ConsommationPDL) -> str:
    """Label of the period of a row: its month, or ``Année N`` for an
    imported yearly total."""
    if row.periodicite == PeriodiciteConsommationEnum.annuelle.value:
        return f"Année {row.annee}"
    return f"{FRENCH_MONTHS[row.mois]} {row.annee}"


def _dernier_mois_attendu(annee: int, today: date) -> int:
    """Return the last month expected for a consumption year.

    Past and future years expect all 12 months. For the current year, only
    the months elapsed so far (up to the previous month, matching the
    manual-entry limit) are expected: a month that cannot have been
    entered yet is not a missing data point.
    """
    if annee == today.year:
        return today.month - 1
    return 12


async def get_agregations_annuelles(
    db: AsyncSession,
    pdl_id: UUID,
    today: date | None = None,
) -> list[ConsommationAgregationAnnuelleSchema]:
    """Compute annual aggregations of resolved monthly consumptions.

    The list spans from ``ANNEE_DEBUT_AGREGATIONS_ANNUELLES`` (or the first
    recorded year when it is earlier) to the current year (inclusive), so
    years without any row are still represented with the
    ``donnee_manquante`` status, even for a PDL without any consumption
    row. Each month contributes its *effective*
    value (see ``compute_consommation_effective``): the selected source
    when the conflict is arbitrated, the manual value when the conflict is
    unresolved, and the only available value otherwise.

    For each year, the status is:
    - ``donnee_manquante`` if at least one expected month has no resolved
      value (takes precedence over conflicts);
    - ``conflit`` if at least one month holds an unresolved manual/API
      conflict;
    - ``annee_en_cours`` for the current year, when no missing data or
      conflict has been detected on the elapsed months;
    - ``renseignee`` otherwise.

    The month-level detail driving the status is always exposed:
    ``mois_manquants`` lists the expected months without a resolved value
    and ``mois_en_conflit`` the months holding an unresolved manual/API
    conflict (both as 1-12 integers, sorted ascending).

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        Annual aggregations sorted by year ascending; never empty.
    """
    today = today or date.today()

    stmt = (
        select(ConsommationPDL)
        .where(ConsommationPDL.pdl_id == pdl_id)
        .order_by(ConsommationPDL.annee, ConsommationPDL.mois)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    facteurs = await ajustement_service.facteurs_du_pdl(db, pdl_id)
    pdl = await _get_pdl_by_id(db, pdl_id)

    return agreger_par_annee(
        rows,
        today,
        facteurs=facteurs,
        type_energie=pdl.type_energie if pdl else "",
        unit=pdl.unit if pdl else "",
        source=pdl.source if pdl else None,
    )


def agreger_par_annee(
    rows: list[ConsommationPDL],
    today: date,
    taux: float = 100.0,
    facteurs: FacteurIndex | None = None,
    *,
    type_energie: str,
    unit: str,
    source: str | None = None,
) -> list[ConsommationAgregationAnnuelleSchema]:
    """Build the annual aggregations of one PDL from its consumption rows.

    Pure counterpart of ``get_agregations_annuelles`` (same year window,
    statuses and month detail) with an optional allocation rate; a row of
    annual periodicity counts for every expected month of its year. Each
    year's ``quantite`` is the sum of the effective monthly values × ``taux``
    / 100, rounded once to 2 decimals. Statuses and month lists describe the
    PDL itself and never depend on the rate, so a PDL attached at 0 % keeps
    its real ``donnee_manquante`` / ``conflit`` years with zero quantities.

    ``quantite_kwh`` is the same total in kWh of final energy: the rows of a
    network PDL all share the PDL's unit, so one rate (``kwh_rate``) applies
    to the whole year, before the allocation rate and the single rounding.
    Null when the pair (energy, unit) has no rate. ``quantite_kwh_ajustee``
    is ``quantite_ajustee`` × that rate (conversion and climatic adjustment
    commute), null as soon as one of the two is.

    Args:
        rows: Consumption rows of a single PDL (any order)
        today: Reference date driving the expected-month window
        taux: Allocation rate in % (100 for the PDL-level view)
        facteurs: Climatic factors of the PDL's site(s); each year then
            carries ``quantite_ajustee`` (every resolved month × its factor,
            summed, then prorated; null as soon as one resolved month has no
            factor) and the annual ``ajustement`` block
        type_energie: Energy of the PDL, drives the kWh rate
        unit: Unit of the PDL (kWh for a network PDL, or m3 for network gas)
        source: Origin of the PDL; the kWh of an Operat import are already
            final energy and keep a rate of 1

    Returns:
        Annual aggregations sorted by year ascending; never empty.
    """
    rate = kwh_rate(type_energie, unit, source=source)
    rows_by_year: dict[int, list[ConsommationPDL]] = {}
    for row in rows:
        rows_by_year.setdefault(row.annee, []).append(row)

    premiere_annee = min([ANNEE_DEBUT_AGREGATIONS_ANNUELLES, *rows_by_year])
    derniere_annee = max([today.year, *rows_by_year])

    agregations: list[ConsommationAgregationAnnuelleSchema] = []
    for annee in range(premiere_annee, derniere_annee + 1):
        mois_attendus = set(range(1, _dernier_mois_attendu(annee, today) + 1))
        mois_renseignes: set[int] = set()
        mois_en_conflit: set[int] = set()
        quantite = 0.0
        quantite_ajustee: float | None = 0.0

        for row in rows_by_year.get(annee, []):
            valeur = compute_consommation_effective(row)
            if valeur is not None:
                # An annual row (imported Operat total, stored on January)
                # covers every month of its year.
                if row.periodicite == PeriodiciteConsommationEnum.annuelle.value:
                    mois_renseignes |= mois_attendus
                else:
                    mois_renseignes.add(row.mois)
                quantite += valeur
                if facteurs is not None and quantite_ajustee is not None:
                    ajustee = facteurs.appliquer(
                        valeur, periode_de(row.annee, row.mois, row.periodicite)
                    )
                    quantite_ajustee = (
                        None if ajustee is None else quantite_ajustee + ajustee
                    )
            if _is_conflict_row(row):
                mois_en_conflit.add(row.mois)
        if facteurs is None or not mois_renseignes:
            quantite_ajustee = None

        mois_manquants = mois_attendus - mois_renseignes
        if mois_manquants:
            statut = ConsommationAgregationStatutEnum.donnee_manquante
        elif mois_en_conflit:
            statut = ConsommationAgregationStatutEnum.conflit
        elif annee == today.year:
            statut = ConsommationAgregationStatutEnum.annee_en_cours
        else:
            statut = ConsommationAgregationStatutEnum.renseignee

        agregations.append(
            ConsommationAgregationAnnuelleSchema(
                annee=annee,
                quantite=round(quantite * taux / 100, 2),
                quantite_kwh=(
                    None if rate is None else round(quantite * rate * taux / 100, 2)
                ),
                statut=statut,
                mois_manquants=sorted(mois_manquants),
                mois_en_conflit=sorted(mois_en_conflit),
                quantite_ajustee=(
                    None
                    if quantite_ajustee is None
                    else round(quantite_ajustee * taux / 100, 2)
                ),
                quantite_kwh_ajustee=(
                    None
                    if quantite_ajustee is None or rate is None
                    else round(quantite_ajustee * rate * taux / 100, 2)
                ),
                ajustement=(
                    facteurs.ajustement((annee, None)) if facteurs is not None else None
                ),
            )
        )

    return agregations


async def get_consommations_pdl_mensuelles_by_site(
    db: AsyncSession,
    site_id: UUID,
    annee: int | None = None,
) -> list[PDLConsommationsMensuellesResponse]:
    """List the network PDLs attached to a site with prorated monthly values.

    A PDL is attached to the site when at least one ``distribution_pdl`` row
    targets it; a dissociated PDL has no such row and is not returned. Only
    network classes (electricity, natural gas, RCU/RFU) are considered:
    off-network PDLs track deliveries, not monthly consumptions.

    The allocation rate to the site is the sum of the PDL's distribution
    percentages on that site — a single row in sites mode, one row per
    building in batiments mode — so both modes share the same formula. Each
    stored month exposes its *effective* value (see
    ``compute_consommation_effective``) multiplied by that rate, rounded to
    2 decimals, together with the derived row ``statut``. A PDL attached at
    0 % is still listed (zero quantities) and a PDL without any consumption
    row comes back with an empty ``consommations`` list. Aggregation across
    PDLs is left to the caller.

    Args:
        db: Async database session
        site_id: UUID of the site
        annee: Optional year filter; without it every stored month is returned

    Returns:
        PDLs sorted by energy type then identifier, each with its months
        sorted by year then month ascending; empty when the site has no
        attached network PDL.
    """
    pdl_rows = await get_pdls_of_site(db, site_id, NETWORK_PDL_CLASSES)
    if not pdl_rows:
        return []

    rows_by_pdl = await get_consommations_by_pdls(
        db, [row.id for row in pdl_rows], annee=annee
    )
    facteurs = await ajustement_service.facteurs_du_site(db, site_id)

    result: list[PDLConsommationsMensuellesResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        result.append(
            PDLConsommationsMensuellesResponse(
                pdl_id=pdl.id,
                pdl_identifier=pdl.pdl_identifier,
                type_energie=pdl.type_energie,
                unit=pdl.unit,
                taux_affectation=taux,
                consommations=proratiser_mois(
                    rows_by_pdl.get(pdl.id, []),
                    taux,
                    facteurs=facteurs,
                    type_energie=pdl.type_energie,
                    unit=pdl.unit,
                    source=pdl.source,
                ),
            )
        )

    return result


def proratiser_mois(
    rows: list[ConsommationPDL],
    taux: float,
    facteurs: FacteurIndex | None = None,
    *,
    type_energie: str,
    unit: str,
    source: str | None = None,
) -> list[ConsommationMensuelleProrateeSchema]:
    """Prorate the stored months of one PDL by its allocation rate.

    Each row exposes its *effective* value (``compute_consommation_effective``)
    × ``taux`` / 100, rounded to 2 decimals, with the derived row ``statut``,
    and the same value in kWh of final energy (× the PDL's ``kwh_rate``,
    null without a rate). With ``facteurs``, the climate-adjusted values
    (prorated value × factor of the row's period, raw and in kWh) and the
    ``ajustement`` block come along. Rows without any value (forbidden by the DB
    constraint) are skipped defensively. Row order is preserved.
    """
    rate = kwh_rate(type_energie, unit, source=source)
    consommations: list[ConsommationMensuelleProrateeSchema] = []
    for row in rows:
        valeur = compute_consommation_effective(row)
        if valeur is None:
            continue
        quantite = round(valeur * taux / 100, 2)
        periode = periode_de(row.annee, row.mois, row.periodicite)
        ajustee, ajustement = _appliquer_ajustement(facteurs, quantite, periode)
        kwh = None if rate is None else valeur * rate * taux / 100
        consommations.append(
            ConsommationMensuelleProrateeSchema(
                annee=row.annee,
                mois=row.mois,
                quantite=quantite,
                quantite_kwh=None if kwh is None else round(kwh, 2),
                statut=compute_consommation_statut(row),
                periodicite=row.periodicite,
                consommation_ajustee=ajustee,
                quantite_kwh_ajustee=(
                    None if facteurs is None else facteurs.appliquer(kwh, periode)
                ),
                ajustement=ajustement,
            )
        )
    return consommations


async def get_agregations_annuelles_by_site(
    db: AsyncSession,
    site_id: UUID,
    today: date | None = None,
) -> list[PDLAgregationsAnnuellesResponse]:
    """List the network PDLs attached to a site with prorated annual totals.

    Same PDL selection and allocation rate as
    ``get_consommations_pdl_mensuelles_by_site``; each PDL then carries the
    annual aggregations of ``get_agregations_annuelles`` (year window from
    ``ANNEE_DEBUT_AGREGATIONS_ANNUELLES`` to the current year, statuses and
    month detail) with every ``quantite`` multiplied by the rate. The total
    is rounded once per year, so summing the rounded prorated months of the
    monthly view may differ by a few cents. A PDL without any row still
    exposes every year of the window as ``donnee_manquante``.

    Args:
        db: Async database session
        site_id: UUID of the site
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        PDLs sorted by energy type then identifier, each with its years
        sorted ascending; empty when the site has no attached network PDL.
    """
    today = today or date.today()

    pdl_rows = await get_pdls_of_site(db, site_id, NETWORK_PDL_CLASSES)
    if not pdl_rows:
        return []

    rows_by_pdl = await get_consommations_by_pdls(db, [row.id for row in pdl_rows])
    facteurs = await ajustement_service.facteurs_du_site(db, site_id)

    result: list[PDLAgregationsAnnuellesResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        result.append(
            PDLAgregationsAnnuellesResponse(
                pdl_id=pdl.id,
                pdl_identifier=pdl.pdl_identifier,
                type_energie=pdl.type_energie,
                unit=pdl.unit,
                taux_affectation=taux,
                agregations=agreger_par_annee(
                    rows_by_pdl.get(pdl.id, []),
                    today,
                    taux=taux,
                    facteurs=facteurs,
                    type_energie=pdl.type_energie,
                    unit=pdl.unit,
                    source=pdl.source,
                ),
            )
        )

    return result


async def build_response(
    db: AsyncSession, row: ConsommationPDL
) -> ConsommationPDLResponse:
    """``to_response`` of one row, loading its climatic factors and its PDL."""
    (item,) = await build_responses(db, [row], row.pdl_id)
    return item


async def build_responses(
    db: AsyncSession, rows: list[ConsommationPDL], pdl_id: UUID
) -> list[ConsommationPDLResponse]:
    """``to_response`` of the rows of one PDL: the climatic factors and the
    PDL (energy, unit and source, for the kWh rate) are loaded once for all
    rows."""
    facteurs = await ajustement_service.facteurs_du_pdl(db, pdl_id)
    pdl = await _get_pdl_by_id(db, pdl_id)
    type_energie = pdl.type_energie if pdl else ""
    unit = pdl.unit if pdl else ""
    source = pdl.source if pdl else None
    return [
        to_response(row, facteurs, type_energie=type_energie, unit=unit, source=source)
        for row in rows
    ]


def to_response(
    row: ConsommationPDL,
    facteurs: FacteurIndex | None,
    *,
    type_energie: str,
    unit: str,
    source: str | None = None,
) -> ConsommationPDLResponse:
    """Response of one stored row with its climate-adjusted value, its value
    in kWh of final energy (effective value × the PDL's ``kwh_rate``) and the
    latter adjusted (× the factor of the row's period); each null without
    its factor."""
    item = ConsommationPDLResponse.model_validate(row)
    valeur = compute_consommation_effective(row)
    item.consommation_ajustee, item.ajustement = _appliquer_ajustement(
        facteurs, valeur, periode_de(row.annee, row.mois, row.periodicite)
    )
    item.facteur_kwh = kwh_rate(type_energie, unit, source=source)
    if valeur is not None and item.facteur_kwh is not None:
        kwh = valeur * item.facteur_kwh
        item.quantite_kwh = round(kwh, 2)
        if facteurs is not None:
            item.quantite_kwh_ajustee = facteurs.appliquer(
                kwh, periode_de(row.annee, row.mois, row.periodicite)
            )
    return item


async def get_consommations_by_pdls(
    db: AsyncSession,
    pdl_ids: list[UUID],
    annee: int | None = None,
) -> dict[UUID, list[ConsommationPDL]]:
    """Group the consumption rows of several PDLs by PDL id.

    Rows are sorted by year then month ascending within each PDL; an
    optional ``annee`` keeps only that year. A PDL without any row is absent
    from the mapping.
    """
    stmt = (
        select(ConsommationPDL)
        .where(ConsommationPDL.pdl_id.in_(pdl_ids))
        .order_by(ConsommationPDL.pdl_id, ConsommationPDL.annee, ConsommationPDL.mois)
    )
    if annee is not None:
        stmt = stmt.where(ConsommationPDL.annee == annee)

    rows_by_pdl: dict[UUID, list[ConsommationPDL]] = {}
    for row in (await db.execute(stmt)).scalars():
        rows_by_pdl.setdefault(row.pdl_id, []).append(row)
    return rows_by_pdl


async def _get_pdl_by_id(db: AsyncSession, pdl_id: UUID) -> PDL | None:
    """Fetch a PDL by id without any business validation (for audit context)."""
    return (await db.execute(select(PDL).where(PDL.id == pdl_id))).scalar_one_or_none()


def validate_pdl_is_network(pdl: PDL) -> None:
    """Validate that a PDL is a network type. For non network type PDL, use LivraisonPDL

    Args:
        pdl: The PDL model instance

    Raises:
        PDLNotNetworkError: If PDL is not a network type
    """
    if pdl.energy_class not in NETWORK_PDL_CLASSES:
        raise PDLNotNetworkError(
            pdl_id=pdl.id,
            energy_class=pdl.energy_class,
        )


def validate_mois_saisie(annee: int, mois: int, today: date | None = None) -> None:
    """Validate that the entered year/month does not exceed the previous month.

    Entry is limited to the month preceding the current one: with today in
    June 2026, the latest allowed month is May 2026.

    Args:
        annee: Year of the consumption entry
        mois: Month of the consumption entry (1-12)
        today: Reference date (defaults to the current date; injectable for tests)

    Raises:
        ConsommationPDLMoisInvalideError: If (annee, mois) is beyond the
            previous month
    """
    today = today or date.today()
    previous_month_last_day = today.replace(day=1) - timedelta(days=1)
    if (annee, mois) > (previous_month_last_day.year, previous_month_last_day.month):
        raise ConsommationPDLMoisInvalideError(
            annee_max=previous_month_last_day.year,
            mois_max=previous_month_last_day.month,
        )


async def get_pdl_for_consommation(
    db: AsyncSession,
    pdl_id: UUID,
    op_id: str | None = None,
) -> PDL:
    """Get and validate a PDL for consumption operations.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        op_id: Optional OP scope. A PDL belonging to another OP is reported
            as not found (same 404 as an unknown PDL), so a cross-OP
            reference never discloses another tenant's PDL — used by PUT to
            keep an existing row within its own OP.

    Returns:
        The PDL model instance

    Raises:
        PDLNotFoundError: If PDL does not exist (or lies outside ``op_id``)
        PDLNotNetworkError: If PDL is not a network type
    """
    stmt = select(PDL).where(PDL.id == pdl_id)
    if op_id is not None:
        stmt = stmt.where(PDL.op_id == op_id)
    result = await db.execute(stmt)
    pdl = result.scalar_one_or_none()

    if not pdl:
        raise PDLNotFoundError(pdl_id=pdl_id)

    validate_pdl_is_network(pdl)

    return pdl


async def _get_existing_row(
    db: AsyncSession,
    pdl_id: UUID,
    annee: int,
    mois: int,
    exclude_id: UUID | None = None,
) -> ConsommationPDL | None:
    """Fetch the consumption row for the same PDL, year and month, if any.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        annee: Year of the consumption entry
        mois: Month of the consumption entry
        exclude_id: Row to ignore (the one being moved by PUT/PATCH)

    Returns:
        The existing ConsommationPDL row or None
    """
    stmt = select(ConsommationPDL).where(
        ConsommationPDL.pdl_id == pdl_id,
        ConsommationPDL.annee == annee,
        ConsommationPDL.mois == mois,
    )
    if exclude_id is not None:
        stmt = stmt.where(ConsommationPDL.id != exclude_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_consommation_pdl_by_id(
    db: AsyncSession,
    consommation_pdl_id: UUID,
) -> ConsommationPDL | None:
    """Get a consumption record by its ID.

    Args:
        db: Async database session
        consommation_pdl_id: UUID of the consumption record

    Returns:
        ConsommationPDL model or None if not found
    """
    stmt = select(ConsommationPDL).where(ConsommationPDL.id == consommation_pdl_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_consommations_pdl_by_pdl(
    db: AsyncSession,
    pdl_id: UUID,
    annee: int | None = None,
    mois: int | None = None,
    page: int | None = None,
    page_size: int | None = None,
) -> list[ConsommationPDL]:
    """Get consumption records for a PDL.

    Results are sorted by year then month descending (most recent first).

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        annee: If provided, only records for this year are returned.
        mois: If provided, only records for this month are returned
            (meaningful together with annee).
        page: Page number (1-indexed). If provided, enables pagination.
        page_size: Items per page. Defaults to 50 if page is provided.

    Returns:
        List of ConsommationPDL models
    """
    stmt = select(ConsommationPDL).where(ConsommationPDL.pdl_id == pdl_id)

    if annee is not None:
        stmt = stmt.where(ConsommationPDL.annee == annee)
    if mois is not None:
        stmt = stmt.where(ConsommationPDL.mois == mois)

    stmt = stmt.order_by(
        ConsommationPDL.annee.desc(),
        ConsommationPDL.mois.desc(),
    )

    # Apply pagination if page is provided
    if page is not None:
        effective_page_size = page_size if page_size is not None else 50
        stmt = stmt.offset((page - 1) * effective_page_size).limit(effective_page_size)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def count_consommations_pdl_by_pdl(
    db: AsyncSession,
    pdl_id: UUID,
    annee: int | None = None,
    mois: int | None = None,
) -> int:
    """Count total consumption records for a PDL.

    Applies the same year/month filter as
    :func:`get_consommations_pdl_by_pdl` so that paginated totals stay
    consistent with the filtered list.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        annee: If provided, only records for this year are counted.
        mois: If provided, only records for this month are counted.

    Returns:
        Total number of consumption records for the PDL matching the filter
    """
    stmt = (
        select(func.count())
        .select_from(ConsommationPDL)
        .where(ConsommationPDL.pdl_id == pdl_id)
    )

    if annee is not None:
        stmt = stmt.where(ConsommationPDL.annee == annee)
    if mois is not None:
        stmt = stmt.where(ConsommationPDL.mois == mois)

    return (await db.execute(stmt)).scalar() or 0


async def _commit_or_raise_duplicate(db: AsyncSession) -> None:
    """Commit the session, converting unique violations into a business error.

    The unique constraint on (pdl_id, annee, mois) is the last line of
    defense against concurrent inserts of the same month.

    Args:
        db: Async database session

    Raises:
        ConsommationPDLDuplicateError: If the commit violates the unique
            constraint on (pdl_id, annee, mois)
    """
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConsommationPDLDuplicateError() from exc


async def create_consommation_pdl(
    db: AsyncSession,
    data: ConsommationPDLCreate,
    current_user: UserResponse,
) -> ConsommationPDL:
    """Create a monthly consumption record.

    Validates that:
    - PDL exists and is a network type
    - The entered year/month does not exceed the previous month
    - No consumption (manual OR API-retrieved) exists yet for the same
      (PDL, year, month)

    A month already covered by a telemetered value is never overwritten
    nor merged here: a manual/API conflict only exists when the manual
    entry predates the API synchronization. Correcting a telemetered
    month goes through the arbitration endpoint (sourceRetenue =
    'manuelle' with a consommation), which is the "saisir une correction"
    flow.

    The acting user is denormalized on the row (saisie_user_id/name/at) so
    that list views can display the entry author without audit-log reads.

    Args:
        db: Async database session
        data: Validated consumption creation data
        current_user: Authenticated user performing the entry

    Returns:
        Created ConsommationPDL model

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotNetworkError: If PDL is not a network type
        ConsommationPDLMoisInvalideError: If the year/month is beyond the
            previous month
        ConsommationPDLDuplicateError: If a consumption already exists for
            the same PDL, year and month
    """
    # Validate PDL
    pdl = await get_pdl_for_consommation(db, data.pdl_id)

    validate_mois_saisie(data.annee, data.mois)

    if await _get_existing_row(db, data.pdl_id, data.annee, data.mois) is not None:
        raise ConsommationPDLDuplicateError()

    consommation = _new_manual_row(data.pdl_id, data, current_user)

    db.add(consommation)
    await _commit_or_raise_duplicate(db)
    await db.refresh(consommation)
    await queue_pdl_sites_climat_refresh(db, data.pdl_id)

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    await _log_manual_row_created(consommation, audit_kwargs, op_name)

    return consommation


def _new_manual_row(
    pdl_id: UUID,
    item: ConsommationPDLManualInput,
    current_user: UserResponse,
) -> ConsommationPDL:
    """Build (without adding it) a manual consumption row entered by the user.

    The acting user is denormalized on the row (saisie_user_id/name/at).
    """
    return ConsommationPDL(
        pdl_id=pdl_id,
        annee=item.annee,
        mois=item.mois,
        consommation=item.consommation,
        cout=item.cout,
        saisie_user_id=current_user.id,
        saisie_user_name=user_display_name(current_user),
        saisie_at=datetime.now(UTC),
    )


async def _log_manual_row_created(
    consommation: ConsommationPDL,
    audit_kwargs: dict,
    op_name: str | None,
) -> None:
    """Audit the creation of a manual consumption row."""
    await log_create_audit(
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=consommation.id,
        entity_name=f"{FRENCH_MONTHS[consommation.mois]} {consommation.annee}",
        new_values=extract_values(consommation),
        op_name=op_name,
        **audit_kwargs,
    )


async def replace_consommation_pdl(
    db: AsyncSession,
    consommation_pdl_id: UUID,
    data: ConsommationPDLReplace,
    current_user: UserResponse,
) -> ConsommationPDL | None:
    """Replace a consumption record completely (PUT operation).

    Full replacement of the manual fields: an omitted cout is cleared to
    NULL. The saisie_* author/date columns are refreshed with the acting
    user. On a row whose retained source is 'api', the manual entry becomes
    a manual correction (see _switch_to_manual_correction).

    The body's ``pdl_id`` may point to another PDL, but only within the OP of
    the row's current PDL: the caller is authorized on that OP, so a target
    PDL of another OP is treated as not found. The row can therefore never be
    re-pointed at another tenant's PDL (cross-tenant write).

    Args:
        db: Async database session
        consommation_pdl_id: UUID of the consumption record to replace
        data: Validated replacement data
        current_user: Authenticated user performing the replacement

    Returns:
        Updated ConsommationPDL model or None if not found

    Raises:
        PDLNotFoundError: If the new PDL does not exist or belongs to another OP
        PDLNotNetworkError: If new PDL is not a network type
        ConsommationPDLMoisInvalideError: If the year/month is beyond the
            previous month
        ConsommationPDLDuplicateError: If the new values collide with an
            existing record for the same PDL, year and month
    """
    loaded = await get_consommation_pdl_and_op_id(db, consommation_pdl_id)
    if not loaded:
        return None
    consommation, row_op_id = loaded

    # Validate PDL (may be the same or a different one, but only within the
    # row's OP). Checked before the month duplicate check, which would
    # otherwise confirm another OP's data through a 409.
    pdl = await get_pdl_for_consommation(db, data.pdl_id, op_id=row_op_id)

    validate_mois_saisie(data.annee, data.mois)

    if (
        await _get_existing_row(
            db, data.pdl_id, data.annee, data.mois, exclude_id=consommation.id
        )
        is not None
    ):
        raise ConsommationPDLDuplicateError()

    # A manual entry on a row retained 'api' becomes a manual correction
    switch_to_manual = _is_api_retained(consommation)
    changes = data.model_dump()
    if switch_to_manual:
        changes.update(_MANUAL_CORRECTION_CHANGES)
    old_values, new_values = capture_changes(consommation, changes)

    # Update all fields
    consommation.pdl_id = data.pdl_id
    consommation.annee = data.annee
    consommation.mois = data.mois
    consommation.consommation = data.consommation
    consommation.cout = data.cout
    consommation.saisie_user_id = current_user.id
    consommation.saisie_user_name = user_display_name(current_user)
    consommation.saisie_at = datetime.now(UTC)

    if switch_to_manual:
        _switch_to_manual_correction(consommation, current_user)

    await _commit_or_raise_duplicate(db)
    await db.refresh(consommation)

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    await log_update_audit(
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=consommation.id,
        entity_name=f"{FRENCH_MONTHS[consommation.mois]} {consommation.annee}",
        old_values=old_values,
        new_values=new_values,
        reason=CONSOMMATION_PDL_CORRECTION_MANUELLE_AUTO if switch_to_manual else None,
        op_name=await get_op_name_by_id(db, audit_kwargs.get("op_id")),
        **audit_kwargs,
    )

    return consommation


async def update_consommation_pdl(
    db: AsyncSession,
    consommation_pdl_id: UUID,
    data: ConsommationPDLUpdate,
    current_user: UserResponse,
) -> ConsommationPDL | None:
    """Partially update a consumption record (PATCH operation).

    Only updates fields that are provided (not None). Manual fields never
    touch the API-retrieved values; source_retenue is the only way for the
    user to arbitrate a manual/API conflict, and must always come with a
    replacement reason (motif). Clearing source_retenue is not supported
    by PATCH semantics (None means "not provided").

    Author/date denormalization: a manual value change refreshes the
    saisie_* columns, a source selection sets the selection_* columns.

    A manual value written on a row whose retained source is 'api' (and
    without an explicit source_retenue in the same call) flips the row to a
    manual correction: see _switch_to_manual_correction.

    Args:
        db: Async database session
        consommation_pdl_id: UUID of the consumption record to update
        data: Validated update data (partial)
        current_user: Authenticated user performing the update

    Returns:
        Updated ConsommationPDL model or None if not found

    Raises:
        ConsommationPDLMoisInvalideError: If the resulting year/month is
            beyond the previous month
        ConsommationPDLSourceInvalideError: If the selected source has no
            corresponding value on the record
        ConsommationPDLMotifRequisError: If a source is selected without a
            replacement reason
        ConsommationPDLDuplicateError: If the new values collide with an
            existing record for the same PDL, year and month
    """
    consommation = await get_consommation_pdl_by_id(db, consommation_pdl_id)
    if not consommation:
        return None

    if data.annee is not None or data.mois is not None:
        effective_annee = data.annee if data.annee is not None else consommation.annee
        effective_mois = data.mois if data.mois is not None else consommation.mois
        validate_mois_saisie(effective_annee, effective_mois)
        if (
            await _get_existing_row(
                db,
                consommation.pdl_id,
                effective_annee,
                effective_mois,
                exclude_id=consommation.id,
            )
            is not None
        ):
            raise ConsommationPDLDuplicateError()

    if data.source_retenue is not None:
        # A source selection must always be justified by a motif
        if data.motif is None:
            raise ConsommationPDLMotifRequisError()

        # The selected source must have a value on the record (taking the
        # manual value provided in this same PATCH into account).
        effective_consommation = (
            data.consommation
            if data.consommation is not None
            else consommation.consommation
        )
        if (
            data.source_retenue == ConsommationSourceEnum.api
            and consommation.consommation_api is None
        ) or (
            data.source_retenue == ConsommationSourceEnum.manuelle
            and effective_consommation is None
        ):
            raise ConsommationPDLSourceInvalideError(source=data.source_retenue.value)

    # A manual entry on a row retained 'api' becomes a manual correction,
    # unless the caller arbitrates explicitly in the same call
    switch_to_manual = (
        data.consommation is not None
        and data.source_retenue is None
        and _is_api_retained(consommation)
    )
    changes = data.model_dump(exclude_unset=True)
    if switch_to_manual:
        changes.update(_MANUAL_CORRECTION_CHANGES)
    old_values, new_values = capture_changes(consommation, changes)

    # Update only provided fields
    if data.annee is not None:
        consommation.annee = data.annee

    if data.mois is not None:
        consommation.mois = data.mois

    if data.consommation is not None:
        consommation.consommation = data.consommation

    if data.cout is not None:
        consommation.cout = data.cout

    if data.consommation is not None or data.cout is not None:
        consommation.saisie_user_id = current_user.id
        consommation.saisie_user_name = user_display_name(current_user)
        consommation.saisie_at = datetime.now(UTC)

    if switch_to_manual:
        _switch_to_manual_correction(consommation, current_user)

    if data.source_retenue is not None:
        consommation.source_retenue = data.source_retenue.value
        consommation.motif = data.motif.value
        consommation.motif_precision = (
            data.motif_precision if data.motif == ConsommationMotifEnum.autre else None
        )
        consommation.selection_user_id = current_user.id
        consommation.selection_user_name = user_display_name(current_user)
        consommation.selection_at = datetime.now(UTC)

    await _commit_or_raise_duplicate(db)
    await db.refresh(consommation)

    pdl = await _get_pdl_by_id(db, consommation.pdl_id)
    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    await log_update_audit(
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=consommation.id,
        entity_name=f"{FRENCH_MONTHS[consommation.mois]} {consommation.annee}",
        old_values=old_values,
        new_values=new_values,
        reason=(
            CONSOMMATION_PDL_CORRECTION_MANUELLE_AUTO
            if switch_to_manual
            else _motif_reason(data)
        ),
        op_name=await get_op_name_by_id(db, audit_kwargs.get("op_id")),
        **audit_kwargs,
    )

    return consommation


def _motif_reason(data: ConsommationPDLUpdate) -> str | None:
    """Human-readable arbitration reason for the audit log, if any."""
    if data.motif is None:
        return None
    if data.motif == ConsommationMotifEnum.autre and data.motif_precision:
        return f"{data.motif.label} : {data.motif_precision}"
    return data.motif.label


# Fields written by _switch_to_manual_correction, for the audit diff
_MANUAL_CORRECTION_CHANGES = {
    "source_retenue": ConsommationSourceEnum.manuelle.value,
    "motif": None,
    "motif_precision": None,
}


def _is_api_retained(consommation: ConsommationPDL) -> bool:
    """Whether the user had retained the telemetered value on this row."""
    return consommation.source_retenue == ConsommationSourceEnum.api.value


def _switch_to_manual_correction(
    consommation: ConsommationPDL, current_user: UserResponse
) -> None:
    """Turn a manual entry on a row retained 'api' into a manual correction.

    Product rule (IS-1692): when the retained source was the telemetered
    one, a new manual value is what the user now wants to see, so the
    retained source flips to 'manuelle' with the acting user as selector.
    The previous arbitration motif justified the Enedis choice and no longer
    applies: it is cleared (no motif is required for this implicit switch,
    the DB only requires a source alongside a motif, not the reverse).
    """
    consommation.source_retenue = ConsommationSourceEnum.manuelle.value
    consommation.motif = None
    consommation.motif_precision = None
    consommation.selection_user_id = current_user.id
    consommation.selection_user_name = user_display_name(current_user)
    consommation.selection_at = datetime.now(UTC)


async def arbitrer_consommation_pdl(
    db: AsyncSession,
    consommation_pdl_id: UUID,
    data: ConsommationPDLArbitrageRequest,
    current_user: UserResponse,
) -> ConsommationPDL | None:
    """Resolve a manual/API conflict by selecting the retained source.

    Thin delegation to update_consommation_pdl so the arbitration rules
    stay in one place: the selected source must hold a value, the choice is
    denormalized (selection_user_id/name/at) and audited with the motif as
    reason. Re-arbitration overwrites a previous choice; passing the fields
    explicitly ensures motif_precision is cleared when leaving the 'autre'
    motif. An optional manual value (only with source 'manuelle', enforced
    by the schema) updates the manual entry in the same call — including on
    an API-only row, where it creates the manual entry and retains it.

    Args:
        db: Async database session
        consommation_pdl_id: UUID of the consumption record
        data: Validated arbitration payload (source, motif, precision)
        current_user: Authenticated user performing the arbitration

    Returns:
        Updated ConsommationPDL model, or None if not found

    Raises:
        ConsommationPDLSourceInvalideError: If the selected source has no
            value on the record
    """
    return await update_consommation_pdl(
        db,
        consommation_pdl_id,
        ConsommationPDLUpdate(
            source_retenue=data.source_retenue,
            motif=data.motif,
            motif_precision=data.motif_precision,
            consommation=data.consommation,
        ),
        current_user,
    )


def resolve_correction_action(
    row: ConsommationPDL | None,
    consommation: float,
) -> ConsommationCorrectionActionEnum:
    """Which action corrects a month to ``consommation`` without leaving a conflict.

    Mirrors what the API does to the row: a PATCH of the manual value only
    leaves the row in conflict when it holds a telemetered value with no
    retained source and the new value differs from it. Only then must the
    manual value be retained through an arbitration (with a motif). A row
    retained 'api' flips to a manual correction on PATCH (IS-1692 rule).

    Args:
        row: The existing row of the (PDL, year, month), if any
        consommation: The new manual value

    Returns:
        ``creee`` without row, ``arbitree`` when a PATCH would leave a
        conflict, ``corrigee`` otherwise
    """
    if row is None:
        return ConsommationCorrectionActionEnum.creee
    if (
        row.consommation_api is not None
        and row.source_retenue is None
        and round(consommation, 2) != round(row.consommation_api, 2)
    ):
        return ConsommationCorrectionActionEnum.arbitree
    return ConsommationCorrectionActionEnum.corrigee


async def corriger_consommation_pdl(
    db: AsyncSession,
    data: ConsommationPDLCorrectionRequest,
    current_user: UserResponse,
) -> tuple[ConsommationPDL, ConsommationCorrectionActionEnum]:
    """Set the manual consumption of a month, whatever the state of the row.

    Picks the action with :func:`resolve_correction_action`, then delegates to
    the create or update service, which keep their own validations, audit and
    commit (a single write, so a single transaction). The motif is only used
    by the arbitration branch, where it is required.

    Args:
        db: Async database session
        data: PDL, month, value and optional motif
        current_user: Authenticated user performing the correction

    Returns:
        The corrected row and the action applied

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotNetworkError: If PDL is not a network type
        ConsommationPDLMoisInvalideError: If the year/month is beyond the
            previous month
        ConsommationPDLMotifRequisError: If the month holds a telemetered
            value with no retained source and no motif is given
    """
    await get_pdl_for_consommation(db, data.pdl_id)
    validate_mois_saisie(data.annee, data.mois)
    row = await _get_existing_row(db, data.pdl_id, data.annee, data.mois)
    action = resolve_correction_action(row, data.consommation)

    if action == ConsommationCorrectionActionEnum.creee:
        created = await create_consommation_pdl(
            db,
            ConsommationPDLCreate(
                pdl_id=data.pdl_id,
                annee=data.annee,
                mois=data.mois,
                consommation=data.consommation,
                cout=data.cout,
            ),
            current_user,
        )
        return created, action

    if action == ConsommationCorrectionActionEnum.arbitree:
        if data.motif is None:
            raise ConsommationPDLMotifRequisError()
        update = ConsommationPDLUpdate(
            consommation=data.consommation,
            cout=data.cout,
            source_retenue=ConsommationSourceEnum.manuelle,
            motif=data.motif,
            motif_precision=data.motif_precision,
        )
    else:
        update = ConsommationPDLUpdate(consommation=data.consommation, cout=data.cout)

    updated = await update_consommation_pdl(db, row.id, update, current_user)
    return updated, action


def _classify_consommation_item(
    item: ConsommationPDLManualInput,
    existing: dict[tuple[int, int], ConsommationPDL],
    seen: set[tuple[int, int]],
) -> SaisieMasseItemResponse[ConsommationPDLManualInput]:
    """Simulation status of one month of a bulk entry (nothing is written)."""
    key = (item.annee, item.mois)
    statut, message = SaisieMasseStatutEnum.a_creer, None
    try:
        validate_mois_saisie(item.annee, item.mois)
    except ConsommationPDLMoisInvalideError as exc:
        statut, message = SaisieMasseStatutEnum.invalide, exc.message
    else:
        if key in seen:
            statut, message = (
                SaisieMasseStatutEnum.invalide,
                SAISIE_MASSE_MOIS_EN_DOUBLE,
            )
        elif key in existing and existing[key].consommation_api is not None:
            statut, message = (
                SaisieMasseStatutEnum.telereleve_en_conflit,
                SAISIE_MASSE_MOIS_TELERELEVE,
            )
        elif key in existing:
            statut, message = (
                SaisieMasseStatutEnum.deja_presente,
                SAISIE_MASSE_MOIS_DEJA_SAISI,
            )
    seen.add(key)
    return SaisieMasseItemResponse(item=item, statut=statut, message=message)


async def saisir_consommations_pdl(
    db: AsyncSession,
    data: ConsommationsPDLSaisieMasseRequest,
    current_user: UserResponse,
) -> SaisieMasseRecapitulatifResponse[ConsommationPDLManualInput]:
    """Bulk entry of the monthly consumptions of a network PDL.

    Without ``confirmer``: classifies every month (to create, already entered,
    telemetered, invalid) and writes nothing. With ``confirmer``: refuses the
    whole entry while a month is invalid, otherwise creates the months to
    create in one transaction and ignores the others. Business rules are the
    ones of the unit creation (``validate_mois_saisie``, one row per month).

    Args:
        db: Async database session
        data: PDL, months and the confirmation flag
        current_user: Authenticated user entering the consumptions

    Returns:
        The recap of the entry, per-month status included

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotNetworkError: If PDL is not a network type
        SaisieMasseInvalideError: If confirmed while a month is invalid
        ConsommationPDLDuplicateError: If a concurrent entry covered one of
            the months in the meantime (nothing is written)
    """
    pdl = await get_pdl_for_consommation(db, data.pdl_id)
    keys = {(item.annee, item.mois) for item in data.items}
    rows = (
        await db.execute(
            select(ConsommationPDL).where(
                ConsommationPDL.pdl_id == data.pdl_id,
                tuple_(ConsommationPDL.annee, ConsommationPDL.mois).in_(keys),
            )
        )
    ).scalars()
    existing = {(row.annee, row.mois): row for row in rows}
    seen: set[tuple[int, int]] = set()
    results = [_classify_consommation_item(item, existing, seen) for item in data.items]

    if not data.confirmer:
        return build_recapitulatif(results, _quantite_consommation, ecrit=False)

    raise_if_invalid(results)
    created = [
        _new_manual_row(data.pdl_id, item, current_user)
        for item in items_to_create(results)
    ]
    if created:
        db.add_all(created)
        await _commit_or_raise_duplicate(db)
        await queue_pdl_sites_climat_refresh(db, data.pdl_id)
        audit_kwargs = pdl_parent_audit_kwargs(pdl)
        op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
        for consommation in created:
            await _log_manual_row_created(consommation, audit_kwargs, op_name)

    return build_recapitulatif(confirmed(results), _quantite_consommation, ecrit=True)


def _quantite_consommation(item: ConsommationPDLManualInput) -> float:
    """Quantity of a consumption item counted by the bulk entry recap."""
    return item.consommation


@dataclass(frozen=True)
class ReleveAPI:
    """One monthly API reading, decoupled from the provider transport layer.

    The transport story maps provider payloads (e.g. SGE MesureMensuelle)
    onto this shape before calling upsert_from_api.
    """

    annee: int
    mois: int
    valeur: float  # kWh
    nature: str | None = None  # raw provider code, normalized at write time


@dataclass
class UpsertAPIResult:
    """Outcome counters of an API batch upsert, for job reporting."""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    ignored: int = 0


# Stored nature domain ('B' = réel, 'E' = estimé); anything else is dropped
_API_NATURES = {"B", "E"}


def _normalize_api_nature(raw: str | None) -> str | None:
    """Map a raw provider nature code onto the stored 'B'/'E' domain.

    Unknown codes (e.g. SGE 'BRUT') become None: the column holds a single
    character and a wrong nature is worse than an absent one.
    """
    return raw if raw in _API_NATURES else None


def _keep_releve(releve: ReleveAPI, valeur: float) -> bool:
    """Whether a reading can be persisted without violating DB checks.

    Mirrors the annee_min, mois_valide and consommation_api_positive
    check constraints (zero is a valid reading); a single bad reading must
    not abort the batch.
    """
    return releve.annee >= 2020 and 1 <= releve.mois <= 12 and valeur >= 0


async def upsert_from_api(
    db: AsyncSession,
    pdl_id: UUID,
    releves: list[ReleveAPI],
    provider: ConsentementProviderEnum = ConsentementProviderEnum.enedis,
    system_actor: str = SYSTEM_ACTOR_ENEDIS,
) -> UpsertAPIResult:
    """Merge monthly API readings into the consumption rows of a PDL.

    Dedicated entry point for API ingestion jobs: the manual create/replace/
    update functions are reserved for user entries and are not reused here.
    Per (annee, mois), the reading is written to the api_* columns only:

    - no existing row: a row is created with the api_* fields set and all
      manual/arbitration fields NULL (derived statut 'api');
    - existing row: only consommation_api, api_provider, api_nature and
      api_updated_at are written — manual fields (consommation, cout,
      saisie_*) and an existing arbitration (source_retenue, motif,
      motif_precision, selection_*) are never touched. A conflict with a
      diverging manual value materializes through the derived 'conflit' statut;
    - identical reading (value rounded to 2 decimals, provider and nature
      unchanged): the row is left untouched (not even api_updated_at) and
      no audit entry is emitted, making replays idempotent.

    Values are rounded to 2 decimals before storage, mirroring manual
    entries, so conflict comparisons need no further rounding. Readings
    that would violate DB check constraints (annee < 2020, mois out of
    range, valeur < 0) and duplicated months within the batch are skipped
    and counted as ignored. This function never clears consommation_api.

    The batch commits atomically; each created/updated row then emits an
    audit entry attributed to the system actor with the parent PDL context.

    Args:
        db: Async database session
        pdl_id: UUID of the target PDL
        releves: Monthly readings to merge
        provider: Data provider written to api_provider
        system_actor: Label of the system actor the audit entries are
            attributed to (the provider's own, e.g. SYSTEM_ACTOR_GRDF)

    Returns:
        UpsertAPIResult with created/updated/unchanged/ignored counters

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotNetworkError: If PDL is not a network type
        ConsommationPDLDuplicateError: If a concurrent insert wins the
            unique constraint on (pdl_id, annee, mois) during commit
    """
    pdl = await get_pdl_for_consommation(db, pdl_id)

    result = UpsertAPIResult()

    kept: dict[tuple[int, int], tuple[float, str | None]] = {}
    for releve in releves:
        valeur = round(releve.valeur, 2)
        key = (releve.annee, releve.mois)
        if not _keep_releve(releve, valeur) or key in kept:
            logger.warning(
                "Ignoring API reading for PDL %s (%s/%s): out of range or "
                "duplicated in batch",
                pdl_id,
                releve.annee,
                releve.mois,
            )
            result.ignored += 1
            continue
        kept[key] = (valeur, _normalize_api_nature(releve.nature))

    if not kept:
        return result

    stmt = select(ConsommationPDL).where(
        ConsommationPDL.pdl_id == pdl_id,
        tuple_(ConsommationPDL.annee, ConsommationPDL.mois).in_(list(kept)),
    )
    existing = {
        (row.annee, row.mois): row for row in (await db.execute(stmt)).scalars()
    }

    now = datetime.now(UTC)
    created_rows: list[ConsommationPDL] = []
    updated_payloads: list[tuple[ConsommationPDL, dict, dict]] = []

    for (annee, mois), (valeur, nature) in kept.items():
        row = existing.get((annee, mois))
        if row is None:
            row = ConsommationPDL(
                pdl_id=pdl_id,
                annee=annee,
                mois=mois,
                consommation_api=valeur,
                api_provider=provider.value,
                api_updated_at=now,
                api_nature=nature,
            )
            db.add(row)
            created_rows.append(row)
            result.created += 1
            continue

        if (
            row.consommation_api == valeur
            and row.api_provider == provider.value
            and row.api_nature == nature
        ):
            result.unchanged += 1
            continue

        old_values, new_values = capture_changes(
            row,
            {
                "consommation_api": valeur,
                "api_provider": provider.value,
                "api_nature": nature,
                "api_updated_at": now,
            },
        )
        row.consommation_api = valeur
        row.api_provider = provider.value
        row.api_nature = nature
        row.api_updated_at = now
        updated_payloads.append((row, old_values, new_values))
        result.updated += 1

    await _commit_or_raise_duplicate(db)
    for row in created_rows:
        await db.refresh(row)
    if created_rows:
        await queue_pdl_sites_climat_refresh(db, pdl_id)

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))

    for row in created_rows:
        await log_create_audit(
            entity_type=ENTITY_CONSOMMATION_PDL,
            entity_id=row.id,
            entity_name=f"{FRENCH_MONTHS[row.mois]} {row.annee}",
            new_values=extract_values(row),
            op_name=op_name,
            system_actor=system_actor,
            **audit_kwargs,
        )
    for row, old_values, new_values in updated_payloads:
        await log_update_audit(
            entity_type=ENTITY_CONSOMMATION_PDL,
            entity_id=row.id,
            entity_name=f"{FRENCH_MONTHS[row.mois]} {row.annee}",
            old_values=old_values,
            new_values=new_values,
            op_name=op_name,
            system_actor=system_actor,
            **audit_kwargs,
        )

    return result


async def delete_consommation_pdl(
    db: AsyncSession,
    consommation_pdl_id: UUID,
) -> bool:
    """Delete a single consumption record.

    Only rows without a telemetered value can be deleted: an API-retrieved
    consumption is never removed by users. On such a row the manual
    correction must be edited or the API value restored via arbitration
    instead.

    Args:
        db: Async database session
        consommation_pdl_id: UUID of the consumption record to delete

    Returns:
        True if deleted, False if not found

    Raises:
        ConsommationPDLApiNonSupprimableError: If the row holds an
            API-retrieved value
    """
    consommation = await get_consommation_pdl_by_id(db, consommation_pdl_id)
    if not consommation:
        return False

    if consommation.consommation_api is not None:
        raise ConsommationPDLApiNonSupprimableError()

    # Capture audit context before the row disappears
    entity_name = f"{FRENCH_MONTHS[consommation.mois]} {consommation.annee}"
    old_values = extract_values(consommation)
    pdl = await _get_pdl_by_id(db, consommation.pdl_id)

    await db.delete(consommation)
    await db.commit()

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    await log_delete_audit(
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=consommation_pdl_id,
        entity_name=entity_name,
        old_values=old_values,
        op_name=await get_op_name_by_id(db, audit_kwargs.get("op_id")),
        **audit_kwargs,
    )

    return True


async def delete_consommations_pdl_by_pdl(
    db: AsyncSession,
    pdl_id: UUID,
) -> int:
    """Delete the manual consumption records of a PDL.

    Same rule as ``delete_consommation_pdl``: a row holding a telemetered
    value is never removed by users, whether it is API-only or carries a
    manual correction on top. Such rows are skipped rather than rejected,
    so the endpoint stays usable on a synchronized PDL.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL

    Returns:
        Number of consumption records actually deleted
    """
    # Capture audit context before the rows disappear
    rows = await get_consommations_pdl_by_pdl(db, pdl_id)
    audited = [
        (row.id, f"{FRENCH_MONTHS[row.mois]} {row.annee}", extract_values(row))
        for row in rows
        if row.consommation_api is None
    ]
    pdl = await _get_pdl_by_id(db, pdl_id)

    result = await db.execute(
        delete(ConsommationPDL).where(
            ConsommationPDL.pdl_id == pdl_id,
            ConsommationPDL.consommation_api.is_(None),
        )
    )
    await db.commit()

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    for row_id, entity_name, old_values in audited:
        await log_delete_audit(
            entity_type=ENTITY_CONSOMMATION_PDL,
            entity_id=row_id,
            entity_name=entity_name,
            old_values=old_values,
            op_name=op_name,
            **audit_kwargs,
        )

    return result.rowcount


async def get_consommation_pdl_kpi(
    db: AsyncSession,
    pdl: PDL,
    today: date | None = None,
) -> ConsommationPDLKPIResponse:
    """Compute consumption KPIs for a PDL.

    The reference period spans January 1st to the end of the previous month
    (the latest month that can be entered): in June 2026 it covers
    2026-01-01 → 2026-05-31. In January, this naturally rolls back to the
    previous year (e.g. on a January 2026 date, the period is the full year
    2025). The latest recorded entry is returned whatever its year.
    anneeCourante and dernierReleve are null when the PDL has no consumption
    value at all; conflits (unresolved manual/API conflicts, all years) and
    couvertureMois (reference-year coverage breakdown) are always present.

    Source priority rule: each row contributes its *effective* consumption
    (see CONSOMMATION_EFFECTIVE_SQL) — the API value if the user selected
    'api', the manual value if they selected 'manuelle', and otherwise the
    manual value with the API value as fallback (manual entry is an assumed
    user correction and takes precedence by default). Costs are manual-only:
    API-only rows contribute no cost and the latest entry's cost may be null.

    Args:
        db: Async database session
        pdl: PDL whose KPIs are computed (provides id and unit)
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        ConsommationPDLKPIResponse with current-period totals and latest
        entry (all null if the PDL has no entry)
    """
    today = today or date.today()

    # Reference period: Jan 1st → end of the previous month. The year of the
    # previous month drives both the totals and the coverage, so January
    # automatically falls back to the previous year (rule 3a / 1a).
    previous_month_last_day = today.replace(day=1) - timedelta(days=1)
    annee_ref = previous_month_last_day.year

    # Latest stored entry: every row holds at least one value (DB
    # constraint), A_UNE_VALEUR_SQL only mirrors it.
    stmt = (
        select(ConsommationPDL)
        .where(ConsommationPDL.pdl_id == pdl.id, A_UNE_VALEUR_SQL)
        .order_by(ConsommationPDL.annee.desc(), ConsommationPDL.mois.desc())
        .limit(1)
    )
    dernier = (await db.execute(stmt)).scalar_one_or_none()

    # Unresolved conflicts to handle, across all years
    stmt = (
        select(ConsommationPDL.annee, ConsommationPDL.mois)
        .where(ConsommationPDL.pdl_id == pdl.id, CONFLIT_SQL)
        .order_by(ConsommationPDL.annee, ConsommationPDL.mois)
    )
    conflit_rows = (await db.execute(stmt)).all()
    conflits = KPIConflitsSchema(
        nombre=len(conflit_rows),
        mois=[
            KPIConflitMoisSchema(
                annee=annee,
                mois=mois,
                libelle=f"{FRENCH_MONTHS[mois]} {annee}",
            )
            for annee, mois in conflit_rows
        ],
    )

    # Reference-year totals and monthly coverage breakdown.
    stmt = (
        select(
            func.coalesce(func.sum(CONSOMMATION_EFFECTIVE_SQL), 0.0),
            func.coalesce(func.sum(ConsommationPDL.cout), 0.0),
            func.count().filter(A_UNE_VALEUR_SQL),
            func.count().filter(ConsommationPDL.consommation.is_not(None)),
            func.coalesce(
                func.bool_or(
                    ConsommationPDL.periodicite
                    == PeriodiciteConsommationEnum.annuelle.value
                ).filter(A_UNE_VALEUR_SQL),
                False,
            ),
        )
        .select_from(ConsommationPDL)
        .where(
            ConsommationPDL.pdl_id == pdl.id,
            ConsommationPDL.annee == annee_ref,
        )
    )
    (
        consommation_annee,
        cout_annee,
        mois_couverts,
        saisies_manuelles,
        a_un_total_annuel,
    ) = (await db.execute(stmt)).one()
    if a_un_total_annuel:
        # An imported yearly total (stored on January) covers every month
        # of its year that could have been entered so far.
        mois_couverts = max(mois_couverts, _dernier_mois_attendu(annee_ref, today))

    facteurs = await ajustement_service.facteurs_du_pdl(db, pdl.id)
    rows_ref = (
        (
            await db.execute(
                select(ConsommationPDL).where(
                    ConsommationPDL.pdl_id == pdl.id,
                    ConsommationPDL.annee == annee_ref,
                )
            )
        ).scalars()
        if facteurs.motif_absence is None
        else []
    )
    consommation_ajustee_annee: float | None = (
        None if facteurs.motif_absence is not None else 0.0
    )
    for row in rows_ref:
        valeur = compute_consommation_effective(row)
        if valeur is None:
            continue
        ajustee = facteurs.appliquer(
            valeur, periode_de(row.annee, row.mois, row.periodicite)
        )
        if ajustee is None:
            consommation_ajustee_annee = None
            break
        consommation_ajustee_annee += ajustee
    if mois_couverts == 0:
        consommation_ajustee_annee = None

    couverture_mois = KPICouvertureMoisSchema(
        mois_couverts=mois_couverts,
        saisies_manuelles=saisies_manuelles,
    )

    if dernier is None:
        return ConsommationPDLKPIResponse(
            conflits=conflits,
            couverture_mois=couverture_mois,
        )

    return ConsommationPDLKPIResponse(
        annee_courante=KPIAnneeCouranteSchema(
            quantite=float(consommation_annee),
            quantite_ajustee=(
                None
                if consommation_ajustee_annee is None
                else round(consommation_ajustee_annee, 2)
            ),
            cout=float(cout_annee),
            unite=pdl.unit,
            couverture=KPICouvertureSchema(
                du=date(annee_ref, 1, 1),
                au=previous_month_last_day,
            ),
        ),
        dernier_releve=KPIDernierReleveSchema(
            annee=dernier.annee,
            mois=dernier.mois,
            quantite=compute_consommation_effective(dernier),
            cout=dernier.cout,
            libelle=_libelle_periode(dernier),
            unite=pdl.unit,
        ),
        conflits=conflits,
        couverture_mois=couverture_mois,
    )


async def get_consommation_pdl_and_op_id(
    db: AsyncSession, consommation_pdl_id: UUID
) -> tuple[ConsommationPDL, str] | None:
    stmt = (
        select(ConsommationPDL, PDL.op_id)
        .select_from(ConsommationPDL)
        .join(PDL, ConsommationPDL.pdl_id == PDL.id)
        .where(ConsommationPDL.id == consommation_pdl_id)
    )

    result = await db.execute(stmt)
    try:
        consommation_pdl, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return consommation_pdl, op_id
