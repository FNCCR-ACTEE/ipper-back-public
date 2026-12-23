"""Service layer for LivraisonPDL (Delivery) operations.

Handles business logic for creating, reading, updating, and deleting
deliveries for off-network PDLs.
"""

from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import delete, extract, func, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_LIVRAISON_PDL
from app.constants.date import FRENCH_MONTHS
from app.constants.energie import kwh_rate, to_kwh
from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES
from app.enums.agregation_annuelle_statut import LivraisonAgregationStatutEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.livraison_source import LivraisonSourceEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.exceptions.livraison_pdl import InvalidUnitForEnergyTypeError
from app.exceptions.pdl import PDLNotFoundError, PDLNotOffNetworkError
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import PDL
from app.ressources.string import SAISIE_MASSE_LIVRAISON_DOUBLON
from app.schemas.livraison_pdl import (
    LivraisonBase,
    LivraisonCreate,
    LivraisonKPIDernierReleveSchema,
    LivraisonMensuelleProrateeSchema,
    LivraisonPDLKPIResponse,
    LivraisonReplace,
    LivraisonResponse,
    LivraisonSaisieMasseItem,
    LivraisonsSaisieMasseRequest,
    LivraisonUpdate,
    PDLLivraisonsAnnuellesResponse,
    PDLLivraisonsMensuellesResponse,
)
from app.schemas.pdl import UNITS_BY_ENERGY_TYPE_CHOICE, UNITS_BY_ENERGY_TYPE_FORCED
from app.schemas.pdl_agregation import LivraisonAgregationAnnuelleSchema
from app.schemas.pdl_kpi import KPIAnneeCouranteSchema, KPICouvertureSchema
from app.schemas.saisie_masse import (
    SaisieMasseItemResponse,
    SaisieMasseRecapitulatifResponse,
)
from app.schemas.user import UserResponse
from app.services import ajustement_climatique as ajustement_service
from app.services.ajustement_climatique import FacteurIndex, Periode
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


def list_allowed_units_for_energy_type(
    energy_type: EnergyTypeEnum | str,
) -> list[str]:
    """Get allowed units for a given energy type.

    Args:
        energy_type: The energy type enum value or string

    Returns:
        List of allowed unit values as strings
    """
    # Convert string to enum if necessary
    if isinstance(energy_type, str):
        try:
            energy_type = EnergyTypeEnum(energy_type)
        except ValueError:
            return []

    # Check forced units first
    forced_unit = UNITS_BY_ENERGY_TYPE_FORCED.get(energy_type)
    if forced_unit:
        return [forced_unit.value]

    # Check choice-based units
    choices = UNITS_BY_ENERGY_TYPE_CHOICE.get(energy_type)
    if choices:
        return [unit.value for unit in choices]

    return []


def validate_unit_for_pdl(
    pdl: PDL,
    unit: EnergyStorageUnitEnum | None,
) -> str:
    """Validate and return the unit for a delivery.

    If unit is not provided, uses the PDL's default unit.
    If unit is provided, validates it against the PDL's energy type.

    Args:
        pdl: The PDL model instance
        unit: Optional unit provided by the user

    Returns:
        The validated unit as a string

    Raises:
        InvalidUnitForEnergyTypeError: If the unit is not valid for the energy type
    """
    allowed_units = list_allowed_units_for_energy_type(pdl.type_energie)

    # If no unit provided, use PDL's default unit
    if unit is None:
        return pdl.unit

    # Validate the provided unit
    unit_value = unit.value
    if unit_value not in allowed_units:
        raise InvalidUnitForEnergyTypeError(
            unit=unit_value,
            energy_type=pdl.type_energie,
            allowed_units=allowed_units,
        )

    return unit_value


async def get_pdl_for_livraison(
    db: AsyncSession,
    pdl_id: UUID,
    op_id: str | None = None,
) -> PDL:
    """Get and validate a PDL for delivery operations.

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
        PDLNotOffNetworkError: If PDL is not off-network type
    """
    stmt = select(PDL).where(PDL.id == pdl_id)
    if op_id is not None:
        stmt = stmt.where(PDL.op_id == op_id)
    result = await db.execute(stmt)
    pdl = result.scalar_one_or_none()

    if not pdl:
        raise PDLNotFoundError(pdl_id=pdl_id)

    if pdl.energy_class != PDLClassEnum.hors_reseau:
        raise PDLNotOffNetworkError(
            pdl_id=pdl_id,
            energy_class=pdl.energy_class,
        )

    return pdl


async def get_livraison_by_id(
    db: AsyncSession,
    livraison_id: UUID,
) -> LivraisonPDL | None:
    """Get a delivery by its ID.

    Args:
        db: Async database session
        livraison_id: UUID of the delivery

    Returns:
        LivraisonPDL model or None if not found
    """
    stmt = select(LivraisonPDL).where(LivraisonPDL.id == livraison_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_livraisons_by_pdl(
    db: AsyncSession,
    pdl_id: UUID,
    page: int | None = None,
    page_size: int | None = None,
) -> list[LivraisonPDL]:
    """Get deliveries for a PDL.

    Results are sorted by delivery date descending (most recent first).

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        page: Page number (1-indexed). If provided, enables pagination.
        page_size: Items per page. Defaults to 50 if page is provided.

    Returns:
        List of LivraisonPDL models
    """
    stmt = (
        select(LivraisonPDL)
        .where(LivraisonPDL.pdl_id == pdl_id)
        .order_by(LivraisonPDL.date_livraison.desc())
    )

    # Apply pagination if page is provided
    if page is not None:
        effective_page_size = page_size if page_size is not None else 50
        stmt = stmt.offset((page - 1) * effective_page_size).limit(effective_page_size)

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def count_livraisons_by_pdl(db: AsyncSession, pdl_id: UUID) -> int:
    """Count total deliveries for a PDL.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL

    Returns:
        Total number of deliveries for the PDL
    """
    stmt = (
        select(func.count())
        .select_from(LivraisonPDL)
        .where(LivraisonPDL.pdl_id == pdl_id)
    )
    return (await db.execute(stmt)).scalar() or 0


async def create_livraison(
    db: AsyncSession,
    data: LivraisonCreate,
    current_user: UserResponse,
) -> LivraisonPDL:
    """Create a new delivery.

    Validates that:
    - PDL exists and is off-network type
    - Unit is valid for the PDL's energy type

    The source and the saisie_* provenance fields are set server-side from
    the authenticated user and frozen at creation.

    Args:
        db: Async database session
        data: Validated delivery creation data
        current_user: Authenticated user entering the delivery

    Returns:
        Created LivraisonPDL model

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotOffNetworkError: If PDL is not off-network type
        InvalidUnitForEnergyTypeError: If unit is invalid for energy type
    """
    # Validate PDL
    pdl = await get_pdl_for_livraison(db, data.pdl_id)

    # Validate and get unit
    unit = validate_unit_for_pdl(pdl, data.unit)

    livraison = _new_manual_livraison(data.pdl_id, data, unit, current_user)

    db.add(livraison)
    await db.commit()
    await db.refresh(livraison)
    await queue_pdl_sites_climat_refresh(db, livraison.pdl_id)
    await _log_livraisons_created(db, pdl, [livraison])

    return livraison


def _new_manual_livraison(
    pdl_id: UUID,
    item: LivraisonBase,
    unit: str,
    current_user: UserResponse,
) -> LivraisonPDL:
    """Build (without adding it) a delivery entered by the user.

    The source and the saisie_* provenance fields are set from the
    authenticated user and frozen at creation.
    """
    return LivraisonPDL(
        pdl_id=pdl_id,
        date_livraison=item.date_livraison,
        quantite_livree=item.quantite_livree,
        unit=unit,
        cout=item.cout,
        stock_avant_livraison=item.stock_avant_livraison,
        source=LivraisonSourceEnum.manuelle.value,
        saisie_user_id=current_user.id,
        saisie_user_name=user_display_name(current_user),
        saisie_at=datetime.now(UTC),
    )


def _livraison_key(livraison_date: date, quantite: float) -> tuple[date, float]:
    """Key of the possible duplicates: same date and same quantity."""
    return livraison_date, round(quantite, 2)


def _classify_livraison_item(
    pdl: PDL,
    item: LivraisonSaisieMasseItem,
    keys: set[tuple[date, float]],
) -> SaisieMasseItemResponse[LivraisonSaisieMasseItem]:
    """Simulation status of one delivery of a bulk entry (nothing is written).

    ``keys`` holds the existing deliveries and the items already classified,
    so a delivery repeated within the call is a possible duplicate too.
    """
    key = _livraison_key(item.date_livraison, item.quantite_livree)
    statut, message = SaisieMasseStatutEnum.a_creer, None
    try:
        validate_unit_for_pdl(pdl, item.unit)
    except InvalidUnitForEnergyTypeError as exc:
        statut, message = SaisieMasseStatutEnum.invalide, exc.message
    else:
        if key in keys:
            statut, message = (
                SaisieMasseStatutEnum.doublon_possible,
                SAISIE_MASSE_LIVRAISON_DOUBLON,
            )
    keys.add(key)
    return SaisieMasseItemResponse(item=item, statut=statut, message=message)


async def saisir_livraisons(
    db: AsyncSession,
    data: LivraisonsSaisieMasseRequest,
    current_user: UserResponse,
) -> SaisieMasseRecapitulatifResponse[LivraisonSaisieMasseItem]:
    """Bulk entry of the deliveries of an off-network PDL.

    Without ``confirmer``: classifies every delivery (to create, possible
    duplicate, invalid unit) and writes nothing. With ``confirmer``: refuses
    the whole entry while a delivery is invalid, otherwise creates the
    deliveries to create in one transaction. Possible duplicates are ignored,
    unless ``creer_doublons`` asks to create them as well.

    Args:
        db: Async database session
        data: PDL, deliveries and the confirmation flags
        current_user: Authenticated user entering the deliveries

    Returns:
        The recap of the entry, per-delivery status included

    Raises:
        PDLNotFoundError: If PDL does not exist
        PDLNotOffNetworkError: If PDL is not off-network type
        SaisieMasseInvalideError: If confirmed while a delivery is invalid
    """
    pdl = await get_pdl_for_livraison(db, data.pdl_id)
    dates = {item.date_livraison for item in data.items}
    rows = await db.execute(
        select(LivraisonPDL.date_livraison, LivraisonPDL.quantite_livree).where(
            LivraisonPDL.pdl_id == data.pdl_id,
            LivraisonPDL.date_livraison.in_(dates),
        )
    )
    keys = {_livraison_key(row_date, quantite) for row_date, quantite in rows}
    results = [_classify_livraison_item(pdl, item, keys) for item in data.items]

    if not data.confirmer:
        return build_recapitulatif(results, _quantite_livraison, ecrit=False)

    raise_if_invalid(results)
    if data.creer_doublons:
        results = [
            r.model_copy(update={"statut": SaisieMasseStatutEnum.a_creer})
            if r.statut == SaisieMasseStatutEnum.doublon_possible
            else r
            for r in results
        ]
    created = [
        _new_manual_livraison(
            data.pdl_id, item, validate_unit_for_pdl(pdl, item.unit), current_user
        )
        for item in items_to_create(results)
    ]
    if created:
        db.add_all(created)
        await db.commit()
        await queue_pdl_sites_climat_refresh(db, data.pdl_id)
        await _log_livraisons_created(db, pdl, created)

    return build_recapitulatif(confirmed(results), _quantite_livraison, ecrit=True)


def _quantite_livraison(item: LivraisonSaisieMasseItem) -> float:
    """Quantity of a delivery item counted by the bulk entry recap."""
    return item.quantite_livree


async def replace_livraison(
    db: AsyncSession,
    livraison_id: UUID,
    data: LivraisonReplace,
) -> LivraisonPDL | None:
    """Replace a delivery completely (PUT operation).

    The body's ``pdl_id`` may point to another PDL, but only within the OP of
    the row's current PDL: the caller is authorized on that OP, so a target
    PDL of another OP is treated as not found and the row can never be
    re-pointed at another tenant's PDL (cross-tenant write).

    Args:
        db: Async database session
        livraison_id: UUID of the delivery to replace
        data: Validated replacement data

    Returns:
        Updated LivraisonPDL model or None if not found

    Raises:
        PDLNotFoundError: If the new PDL does not exist or belongs to another OP
        PDLNotOffNetworkError: If new PDL is not off-network type
        InvalidUnitForEnergyTypeError: If unit is invalid for energy type
    """
    loaded = await get_livraison_pdl_and_op_id(db, livraison_id)
    if not loaded:
        return None
    livraison, row_op_id = loaded

    # Validate PDL (may be the same or a different one, but only within the
    # row's OP) and the unit against its energy type
    pdl = await get_pdl_for_livraison(db, data.pdl_id, op_id=row_op_id)

    # Validate unit for the PDL's energy type
    unit = validate_unit_for_pdl(pdl, data.unit)
    old_values, new_values = capture_changes(
        livraison, {**data.model_dump(), "unit": unit}
    )

    # Update all fields
    ancien_pdl_id = livraison.pdl_id
    livraison.pdl_id = data.pdl_id
    livraison.date_livraison = data.date_livraison
    livraison.quantite_livree = data.quantite_livree
    livraison.unit = unit
    livraison.cout = data.cout
    livraison.stock_avant_livraison = data.stock_avant_livraison

    await db.commit()
    await db.refresh(livraison)
    await queue_pdl_sites_climat_refresh(db, livraison.pdl_id)
    if ancien_pdl_id != livraison.pdl_id:
        await queue_pdl_sites_climat_refresh(db, ancien_pdl_id)
    await _log_livraison_updated(db, pdl, livraison, old_values, new_values)

    return livraison


async def update_livraison(
    db: AsyncSession,
    livraison_id: UUID,
    data: LivraisonUpdate,
) -> LivraisonPDL | None:
    """Partially update a delivery (PATCH operation).

    Only updates fields that are provided (not None).

    Args:
        db: Async database session
        livraison_id: UUID of the delivery to update
        data: Validated update data (partial)

    Returns:
        Updated LivraisonPDL model or None if not found

    Raises:
        InvalidUnitForEnergyTypeError: If unit is invalid for energy type
    """
    livraison = await get_livraison_by_id(db, livraison_id)
    if not livraison:
        return None

    # The PDL validates the unit and carries the audit context
    pdl = (await db.execute(select(PDL).where(PDL.id == livraison.pdl_id))).scalar_one()

    # Update only provided fields
    changes = data.model_dump(
        include={"date_livraison", "quantite_livree", "cout", "stock_avant_livraison"},
        exclude_none=True,
    )
    if data.unit is not None:
        changes["unit"] = validate_unit_for_pdl(pdl, data.unit)
    old_values, new_values = capture_changes(livraison, changes)
    for field, value in changes.items():
        setattr(livraison, field, value)

    await db.commit()
    await db.refresh(livraison)
    await queue_pdl_sites_climat_refresh(db, livraison.pdl_id)
    await _log_livraison_updated(db, pdl, livraison, old_values, new_values)

    return livraison


async def delete_livraison(
    db: AsyncSession,
    livraison_id: UUID,
) -> bool:
    """Delete a single delivery.

    Args:
        db: Async database session
        livraison_id: UUID of the delivery to delete

    Returns:
        True if deleted, False if not found
    """
    livraison = (
        await db.execute(select(LivraisonPDL).where(LivraisonPDL.id == livraison_id))
    ).scalar_one_or_none()
    if livraison is None:
        return False
    pdl_id = livraison.pdl_id
    audited = [_deletion_audit_entry(livraison)]
    await db.execute(delete(LivraisonPDL).where(LivraisonPDL.id == livraison_id))
    await db.commit()
    await _log_livraisons_deleted(db, pdl_id, audited)
    await queue_pdl_sites_climat_refresh(db, pdl_id)
    return True


async def delete_livraisons_by_pdl(
    db: AsyncSession,
    pdl_id: UUID,
) -> int:
    """Delete all deliveries for a PDL.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL

    Returns:
        Number of deliveries deleted
    """
    # Capture audit context before the rows disappear
    rows = (
        (await db.execute(select(LivraisonPDL).where(LivraisonPDL.pdl_id == pdl_id)))
        .scalars()
        .all()
    )
    audited = [_deletion_audit_entry(row) for row in rows]
    result = await db.execute(delete(LivraisonPDL).where(LivraisonPDL.pdl_id == pdl_id))
    await db.commit()
    await _log_livraisons_deleted(db, pdl_id, audited)
    if result.rowcount:
        await queue_pdl_sites_climat_refresh(db, pdl_id)
    return result.rowcount


def _livraison_entity_name(livraison: LivraisonPDL) -> str:
    """Audit name of a delivery: its date, the way users identify it."""
    return f"{livraison.date_livraison:%d/%m/%Y}"


async def _log_livraisons_created(
    db: AsyncSession, pdl: PDL, created: list[LivraisonPDL]
) -> None:
    """Write one CREATE audit row per delivery entered, under its PDL."""
    if not created:
        return
    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    for livraison in created:
        await log_create_audit(
            entity_type=ENTITY_LIVRAISON_PDL,
            entity_id=livraison.id,
            entity_name=_livraison_entity_name(livraison),
            new_values=extract_values(livraison),
            op_name=op_name,
            **audit_kwargs,
        )


async def _log_livraison_updated(
    db: AsyncSession,
    pdl: PDL,
    livraison: LivraisonPDL,
    old_values: dict,
    new_values: dict,
) -> None:
    """Write the UPDATE audit row of a delivery under its (possibly new) PDL.

    Nothing is written when no value changed, the rule of ``log_update_audit``.
    """
    if not old_values:
        return
    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    await log_update_audit(
        entity_type=ENTITY_LIVRAISON_PDL,
        entity_id=livraison.id,
        entity_name=_livraison_entity_name(livraison),
        old_values=old_values,
        new_values=new_values,
        op_name=await get_op_name_by_id(db, audit_kwargs.get("op_id")),
        **audit_kwargs,
    )


def _deletion_audit_entry(livraison: LivraisonPDL) -> tuple[UUID, str, dict]:
    """(id, name, old values) of a delivery, captured before its deletion."""
    return (
        livraison.id,
        _livraison_entity_name(livraison),
        extract_values(livraison),
    )


async def _log_livraisons_deleted(
    db: AsyncSession, pdl_id: UUID, audited: list[tuple[UUID, str, dict]]
) -> None:
    """Write one DELETE audit row per deleted delivery, under its PDL."""
    if not audited:
        return
    pdl = (await db.execute(select(PDL).where(PDL.id == pdl_id))).scalar_one_or_none()
    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    for row_id, entity_name, old_values in audited:
        await log_delete_audit(
            entity_type=ENTITY_LIVRAISON_PDL,
            entity_id=row_id,
            entity_name=entity_name,
            old_values=old_values,
            op_name=op_name,
            **audit_kwargs,
        )


async def get_agregations_annuelles(
    db: AsyncSession,
    pdl_id: UUID,
    today: date | None = None,
) -> list[LivraisonAgregationAnnuelleSchema]:
    """Compute annual aggregations of deliveries for a PDL.

    Deliveries have no manual/API conflict, so the aggregation simply sums
    the delivered quantities per year. The list spans from
    ``ANNEE_DEBUT_AGREGATIONS_ANNUELLES`` (or the first recorded delivery
    year when it is earlier) to the current year (inclusive), so years
    without any delivery are still represented, even for a PDL without
    any delivery:

    - ``aucune_livraison`` for a past year without delivery;
    - ``annee_en_cours`` for the current year (whether or not a delivery
      has been recorded yet);
    - ``renseignee`` for a past year holding at least one delivery.

    Each entry also carries ``nombre_livraisons``, the number of
    deliveries recorded on the year (0 for a year without delivery).

    Args:
        db: Async database session
        pdl_id: UUID of the PDL
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        Annual aggregations sorted by year ascending; never empty.
    """
    today = today or date.today()

    stmt = (
        select(LivraisonPDL)
        .where(LivraisonPDL.pdl_id == pdl_id)
        .order_by(LivraisonPDL.date_livraison)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    pdl = await db.get(PDL, pdl_id)
    facteurs = await ajustement_service.facteurs_du_pdl(db, pdl_id)

    return agreger_par_annee(
        rows, today, facteurs=facteurs, type_energie=pdl.type_energie if pdl else ""
    )


def _periode(row: LivraisonPDL) -> Periode:
    """Climatic period of a delivery: the month it was delivered."""
    return (row.date_livraison.year, row.date_livraison.month)


def _somme_kwh(rows: list[LivraisonPDL], type_energie: str) -> float | None:
    """Sum of the rows converted one by one on their own unit, ``None`` as
    soon as one row has no rate (``to_kwh``). Not rounded."""
    total = 0.0
    for row in rows:
        kwh = to_kwh(type_energie, row.unit, row.quantite_livree)
        if kwh is None:
            return None
        total += kwh
    return total


def _sommes_ajustees(
    rows: list[LivraisonPDL], type_energie: str, facteurs: FacteurIndex | None
) -> tuple[float | None, float | None]:
    """Raw and kWh sums of the rows, each delivery × the climatic factor of
    its delivery month (a delivery is a dated purchase: the factor of the
    month is applied as is, peaks included, product decision IS-2112).

    ``(None, None)`` without factor index, when the site cannot be adjusted
    at all (``motif_absence`` on the index), and as soon as one row's month
    has no factor; the kWh sum is also ``None`` when one row has no
    conversion rate. A year without delivery is a real zero, so an empty
    ``rows`` gives ``(0.0, 0.0)`` on an adjustable site. Not rounded.
    """
    if facteurs is None or facteurs.motif_absence is not None:
        return None, None
    if not rows:
        return 0.0, 0.0
    brut = 0.0
    kwh: float | None = 0.0
    for row in rows:
        facteur = facteurs.facteur(_periode(row))
        if facteur is None:
            return None, None
        brut += row.quantite_livree * facteur
        if kwh is not None:
            row_kwh = to_kwh(type_energie, row.unit, row.quantite_livree)
            kwh = None if row_kwh is None else kwh + row_kwh * facteur
    return brut, kwh


def _proratiser(total: float | None, taux: float) -> float | None:
    """Prorate a total by ``taux`` and round it once (``None`` passes)."""
    return None if total is None else round(total * taux / 100, 2)


def agreger_par_annee(
    rows: list[LivraisonPDL],
    today: date,
    taux: float = 100.0,
    facteurs: FacteurIndex | None = None,
    *,
    type_energie: str,
) -> list[LivraisonAgregationAnnuelleSchema]:
    """Build the annual aggregations of one PDL from its delivery rows.

    Pure counterpart of ``get_agregations_annuelles`` (same year window,
    statuses and delivery count) with an optional allocation rate: each
    year's ``quantite`` is the sum of the delivered quantities × ``taux`` /
    100, rounded once to 2 decimals. ``statut`` and ``nombre_livraisons``
    describe the PDL itself and never depend on the rate, so a PDL attached
    at 0 % keeps its real ``renseignee`` years with zero quantities.

    ``quantite_kwh`` converts each delivery on **its own unit** (a PDL may
    hold deliveries in kg and in kWh) before summing, then applies the rate
    and rounds once; null as soon as one delivery of the year has no rate.
    ``quantite`` keeps summing the raw quantities whatever their unit.

    With ``facteurs``, ``quantite_ajustee`` and ``quantite_kwh_ajustee`` apply
    to each delivery the climatic factor of its delivery month before the
    sum (``_sommes_ajustees``), and the year carries its annual
    ``ajustement`` block.

    Args:
        rows: Delivery rows of a single PDL (any order)
        today: Reference date driving the year window
        taux: Allocation rate in % (100 for the PDL-level view)
        facteurs: Climatic factors of the PDL's site(s), None to skip
        type_energie: Energy of the PDL, drives the kWh rate of each row

    Returns:
        Annual aggregations sorted by year ascending; never empty.
    """
    rows_by_year: dict[int, list[LivraisonPDL]] = {}
    for row in rows:
        rows_by_year.setdefault(row.date_livraison.year, []).append(row)

    premiere_annee = min([ANNEE_DEBUT_AGREGATIONS_ANNUELLES, *rows_by_year])
    derniere_annee = max([today.year, *rows_by_year])

    agregations: list[LivraisonAgregationAnnuelleSchema] = []
    for annee in range(premiere_annee, derniere_annee + 1):
        livraisons_annee = rows_by_year.get(annee, [])
        if annee == today.year:
            statut = LivraisonAgregationStatutEnum.annee_en_cours
        elif livraisons_annee:
            statut = LivraisonAgregationStatutEnum.renseignee
        else:
            statut = LivraisonAgregationStatutEnum.aucune_livraison

        quantite = sum(row.quantite_livree for row in livraisons_annee)
        ajustee, kwh_ajustee = _sommes_ajustees(
            livraisons_annee, type_energie, facteurs
        )
        agregations.append(
            LivraisonAgregationAnnuelleSchema(
                annee=annee,
                quantite=round(quantite * taux / 100, 2),
                quantite_kwh=_proratiser(
                    _somme_kwh(livraisons_annee, type_energie), taux
                ),
                quantite_ajustee=_proratiser(ajustee, taux),
                quantite_kwh_ajustee=_proratiser(kwh_ajustee, taux),
                ajustement=(
                    facteurs.ajustement((annee, None)) if facteurs is not None else None
                ),
                statut=statut,
                nombre_livraisons=len(livraisons_annee),
            )
        )

    return agregations


async def get_livraisons_mensuelles_by_site(
    db: AsyncSession,
    site_id: UUID,
    annee: int | None = None,
) -> list[PDLLivraisonsMensuellesResponse]:
    """List the off-network PDLs attached to a site with prorated monthly deliveries.

    A PDL is attached to a site through its distribution rows (one row in
    sites mode, one per building in batiments mode); its allocation rate is
    the rounded sum of those rows' percentages. Deliveries are grouped by
    month of ``date_livraison``; only months holding at least one delivery
    are returned. Each month carries the summed quantity and the summed
    recorded costs, both multiplied by the rate and rounded once to 2
    decimals (``cout`` is None when no delivery of the month has a cost),
    plus the number of deliveries. A PDL at 0 % is still listed with zero
    quantities and a PDL without any delivery with an empty list. Network
    PDLs are excluded.

    Args:
        db: Async database session
        site_id: UUID of the site
        annee: Optional delivery year filter (every month when None)

    Returns:
        PDLs sorted by energy type then identifier, each with its months
        sorted by year then month ascending; empty when the site has no
        attached off-network PDL.
    """
    pdl_rows = await get_pdls_of_site(db, site_id, [PDLClassEnum.hors_reseau])
    if not pdl_rows:
        return []

    rows_by_pdl = await get_livraisons_by_pdls(
        db, [row.id for row in pdl_rows], annee=annee
    )
    facteurs = await ajustement_service.facteurs_du_site(db, site_id)

    result: list[PDLLivraisonsMensuellesResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        result.append(
            PDLLivraisonsMensuellesResponse(
                pdl_id=pdl.id,
                pdl_identifier=pdl.pdl_identifier,
                type_energie=pdl.type_energie,
                unit=pdl.unit,
                taux_affectation=taux,
                livraisons=agreger_par_mois(
                    rows_by_pdl.get(pdl.id, []),
                    taux,
                    facteurs=facteurs,
                    type_energie=pdl.type_energie,
                ),
            )
        )

    return result


def agreger_par_mois(
    rows: list[LivraisonPDL],
    taux: float,
    facteurs: FacteurIndex | None = None,
    *,
    type_energie: str,
) -> list[LivraisonMensuelleProrateeSchema]:
    """Group the delivery rows of one PDL by month, prorated by ``taux``.

    Only months holding at least one row are returned, sorted by year then
    month ascending. Quantities and recorded costs are summed per month,
    then multiplied by ``taux`` / 100 and rounded once to 2 decimals; the
    cost is None when no row of the month carries one. ``quantite_kwh``
    converts each row on its own unit before summing (null as soon as one
    row of the month has no rate). With ``facteurs``, the month carries its
    climate-adjusted values (× the factor of that month, raw and in kWh) and
    its ``ajustement`` block.
    """
    rows_by_month: dict[tuple[int, int], list[LivraisonPDL]] = {}
    for row in rows:
        rows_by_month.setdefault(_periode(row), []).append(row)

    mensuelles: list[LivraisonMensuelleProrateeSchema] = []
    for (annee, mois), livraisons in sorted(rows_by_month.items()):
        couts = [row.cout for row in livraisons if row.cout is not None]
        ajustee, kwh_ajustee = _sommes_ajustees(livraisons, type_energie, facteurs)
        mensuelles.append(
            LivraisonMensuelleProrateeSchema(
                annee=annee,
                mois=mois,
                quantite=round(
                    sum(row.quantite_livree for row in livraisons) * taux / 100, 2
                ),
                quantite_kwh=_proratiser(_somme_kwh(livraisons, type_energie), taux),
                quantite_ajustee=_proratiser(ajustee, taux),
                quantite_kwh_ajustee=_proratiser(kwh_ajustee, taux),
                ajustement=(
                    facteurs.ajustement((annee, mois)) if facteurs is not None else None
                ),
                cout=round(sum(couts) * taux / 100, 2) if couts else None,
                nombre_livraisons=len(livraisons),
            )
        )
    return mensuelles


async def get_agregations_annuelles_by_site(
    db: AsyncSession,
    site_id: UUID,
    today: date | None = None,
) -> list[PDLLivraisonsAnnuellesResponse]:
    """List the off-network PDLs attached to a site with prorated annual totals.

    Same PDL selection and allocation rate as
    ``get_livraisons_mensuelles_by_site``;
    each PDL then carries the annual aggregations of
    ``get_agregations_annuelles`` (year window from
    ``ANNEE_DEBUT_AGREGATIONS_ANNUELLES`` to the current year, statuses and
    delivery counts) with every ``quantite`` multiplied by the rate. The
    total is rounded once per year, so summing the rounded prorated
    months of the monthly view may differ by a few cents. A PDL without
    any delivery still exposes every year of the window.

    Args:
        db: Async database session
        site_id: UUID of the site
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        PDLs sorted by energy type then identifier, each with its years
        sorted ascending; empty when the site has no attached off-network PDL.
    """
    today = today or date.today()

    pdl_rows = await get_pdls_of_site(db, site_id, [PDLClassEnum.hors_reseau])
    if not pdl_rows:
        return []

    rows_by_pdl = await get_livraisons_by_pdls(db, [row.id for row in pdl_rows])
    facteurs = await ajustement_service.facteurs_du_site(db, site_id)

    result: list[PDLLivraisonsAnnuellesResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        result.append(
            PDLLivraisonsAnnuellesResponse(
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
                ),
            )
        )

    return result


async def get_livraisons_by_pdls(
    db: AsyncSession,
    pdl_ids: list[UUID],
    annee: int | None = None,
) -> dict[UUID, list[LivraisonPDL]]:
    """Group the delivery rows of several PDLs by PDL id.

    Rows are sorted by delivery date ascending within each PDL; an optional
    ``annee`` keeps only the deliveries of that year. A PDL without any row
    is absent from the mapping.
    """
    stmt = (
        select(LivraisonPDL)
        .where(LivraisonPDL.pdl_id.in_(pdl_ids))
        .order_by(LivraisonPDL.pdl_id, LivraisonPDL.date_livraison)
    )
    if annee is not None:
        stmt = stmt.where(extract("year", LivraisonPDL.date_livraison) == annee)

    rows_by_pdl: dict[UUID, list[LivraisonPDL]] = {}
    for row in (await db.execute(stmt)).scalars():
        rows_by_pdl.setdefault(row.pdl_id, []).append(row)
    return rows_by_pdl


async def build_response(db: AsyncSession, row: LivraisonPDL) -> LivraisonResponse:
    """``to_response`` of one delivery, loading its PDL and climatic factors."""
    (item,) = await build_responses(db, [row], row.pdl_id)
    return item


async def build_responses(
    db: AsyncSession, rows: list[LivraisonPDL], pdl_id: UUID
) -> list[LivraisonResponse]:
    """``to_response`` of the deliveries of one PDL: its energy and the
    climatic factors of its site(s) are loaded once for all rows."""
    pdl = await db.get(PDL, pdl_id)
    type_energie = pdl.type_energie if pdl else ""
    facteurs = await ajustement_service.facteurs_du_pdl(db, pdl_id)
    return [to_response(row, facteurs, type_energie=type_energie) for row in rows]


def to_response(
    row: LivraisonPDL, facteurs: FacteurIndex | None = None, *, type_energie: str
) -> LivraisonResponse:
    """Response of one delivery with its value in kWh of final energy
    (``quantite_livree`` × the rate of (``type_energie``, unit of the row),
    both fields null without a rate) and, with ``facteurs``, its values
    adjusted by the climatic factor of the delivery month (raw and in kWh)
    with the ``ajustement`` block."""
    item = LivraisonResponse.model_validate(row)
    item.facteur_kwh = kwh_rate(type_energie, row.unit)
    if item.facteur_kwh is not None:
        item.quantite_kwh = round(row.quantite_livree * item.facteur_kwh, 2)
    if facteurs is not None:
        periode = _periode(row)
        item.quantite_ajustee = facteurs.appliquer(row.quantite_livree, periode)
        item.ajustement = facteurs.ajustement(periode)
        if item.facteur_kwh is not None:
            item.quantite_kwh_ajustee = facteurs.appliquer(
                row.quantite_livree * item.facteur_kwh, periode
            )
    return item


async def get_livraison_pdl_and_op_id(
    db: AsyncSession, livraison_id: UUID
) -> tuple[LivraisonPDL, str] | None:
    """Load a delivery together with the OP of its parent PDL."""
    stmt = (
        select(LivraisonPDL, PDL.op_id)
        .select_from(LivraisonPDL)
        .join(PDL, LivraisonPDL.pdl_id == PDL.id)
        .where(LivraisonPDL.id == livraison_id)
    )

    result = await db.execute(stmt)
    try:
        livraison_pdl, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return livraison_pdl, op_id


async def get_livraison_pdl_kpi(
    db: AsyncSession,
    pdl: PDL,
    today: date | None = None,
) -> LivraisonPDLKPIResponse:
    """Compute delivery KPIs for a PDL.

    KPIs cover the current year (January 1st to today) and include the
    latest delivery recorded on the PDL, whatever its year. Unlike
    consumption, deliveries are recorded on exact dates, so the current-year
    period always runs from January 1st of the current year. All fields are
    null when the PDL has no delivery at all.

    Args:
        db: Async database session
        pdl: PDL whose KPIs are computed (provides id and unit)
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        LivraisonPDLKPIResponse with current-year totals and latest delivery
        (all null if the PDL has no delivery)
    """
    today = today or date.today()

    stmt = (
        select(LivraisonPDL)
        .where(LivraisonPDL.pdl_id == pdl.id)
        .order_by(LivraisonPDL.date_livraison.desc())
        .limit(1)
    )
    derniere = (await db.execute(stmt)).scalar_one_or_none()

    if derniere is None:
        return LivraisonPDLKPIResponse()

    stmt = (
        select(
            func.coalesce(func.sum(LivraisonPDL.quantite_livree), 0.0),
            func.coalesce(func.sum(LivraisonPDL.cout), 0.0),
        )
        .select_from(LivraisonPDL)
        .where(
            LivraisonPDL.pdl_id == pdl.id,
            LivraisonPDL.date_livraison >= date(today.year, 1, 1),
            LivraisonPDL.date_livraison <= today,
        )
    )
    quantite_annee, cout_annee = (await db.execute(stmt)).one()

    return LivraisonPDLKPIResponse(
        annee_courante=KPIAnneeCouranteSchema(
            quantite=float(quantite_annee),
            cout=float(cout_annee),
            unite=pdl.unit,
            couverture=KPICouvertureSchema(
                du=date(today.year, 1, 1),
                au=today,
            ),
        ),
        dernier_releve=LivraisonKPIDernierReleveSchema(
            annee=derniere.date_livraison.year,
            mois=derniere.date_livraison.month,
            quantite=derniere.quantite_livree,
            cout=derniere.cout,
            libelle=(
                f"{FRENCH_MONTHS[derniere.date_livraison.month]} "
                f"{derniere.date_livraison.year}"
            ),
            unite=pdl.unit,
            date_livraison=derniere.date_livraison,
        ),
    )
