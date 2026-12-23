"""Vehicle consumption service layer - Simplified wide table design.

Business logic for vehicle consumption management with automatic kWh calculation.

Pattern: CREATE OR REPLACE (DELETE + INSERT) for idempotent operations.

Simplifications:
- Single wide table (no more parent/details)
- Only 2 units: litre and kwh (no more km)
- No more categories (no conversion complexity)
- Atomic updates for all 4 energies
"""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_CONSOMMATION_VEHICULE, ENTITY_NESTED_FIELDS
from app.constants.energie import LITERS_TO_KWH_RATE
from app.enums.energie_vehicule import EnergieVehiculeEnum
from app.enums.saisie_vehicule_action import SaisieVehiculeActionEnum
from app.enums.unite_consommation import UniteConsommationEnum
from app.models.consommation_vehicule import ConsommationVehicule
from app.schemas.consommation_vehicule import (
    ConsommationVehiculeByEnergieCreate,
    ConsommationVehiculeCreate,
    ConsommationVehiculeSaisie,
    ConsommationVehiculeUpdate,
)
from app.services.audit.helper import (
    capture_changes_nested,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_update_audit,
)
from app.services.organisme_public import get_op_name_by_id


def calculate_kwh(
    valeur: float,
    unit: UniteConsommationEnum,
    energie: EnergieVehiculeEnum,
) -> float:
    """Calculate kWh from consumption value.

    Simplified calculation with only 2 unit types:
    - litre → kWh: Apply ADEME energy factor (L → kWh)
    - kwh → kWh: Direct (no conversion)

    Args:
        valeur: Consumption value
        unit: Unit of measurement (litre or kwh)
        energie: Energy type (essence, diesel, gaz, electric)

    Returns:
        Energy consumption in kWh (rounded to 2 decimals)

    Examples:
        >>> # Direct kWh
        >>> calculate_kwh(1000.0, UniteConsommationEnum.kwh, EnergieVehiculeEnum.electrique)
        1000.0

        >>> # Litres to kWh (diesel: 9.7 kWh/L)
        >>> calculate_kwh(1000.0, UniteConsommationEnum.litre, EnergieVehiculeEnum.diesel)
        9700.0

        >>> # Litres to kWh (essence: 9.1 kWh/L)
        >>> calculate_kwh(1000.0, UniteConsommationEnum.litre, EnergieVehiculeEnum.essence)
        9100.0

        >>> # Zero consumption
        >>> calculate_kwh(0, UniteConsommationEnum.litre, EnergieVehiculeEnum.diesel)
        0.0
    """
    # Early return for zero consumption
    if valeur == 0:
        return 0.0

    # Direct kWh - no conversion
    if unit == UniteConsommationEnum.kwh:
        return round(valeur, 2)

    # Litre → kWh using ADEME energy factor
    if unit == UniteConsommationEnum.litre:
        factor = LITERS_TO_KWH_RATE[energie]
        return round(valeur * factor, 2)

    # Should never reach here due to enum validation
    raise ValueError(f"Unité de consommation non supportée: {unit}")


def calculate_one_energy_kwh(
    energy_data: ConsommationVehiculeByEnergieCreate, energie: EnergieVehiculeEnum
) -> float:
    """Calculate kWh for one energy type from schema data.

    Helper to calculate kWh from ConsommationVehiculeByEnergieCreate schema.

    Args:
        energy_data: Energy consumption data (valeur, unit, nombre_vehicules)
        energie: Energy type (for ADEME factor lookup)

    Returns:
        Calculated kWh for this energy
    """
    return calculate_kwh(energy_data.valeur, energy_data.unit, energie)


async def create_or_replace(
    db: AsyncSession,
    op_id: str,
    data: ConsommationVehiculeCreate,
) -> ConsommationVehicule:
    """Create or replace vehicle consumption for (op_id, annee).

    Pattern: DELETE existing + INSERT new (atomic transaction)
    - Deletes existing consumption for this year if exists
    - Creates new consumption with all 4 energies
    - Calculates kWh for each energy
    - Calculates total kWh (sum of all 4)

    Args:
        db: Async DB session
        op_id: SIREN of organization (string, not UUID)
        data: Validated data with all 4 energies

    Returns:
        New consumption with calculated kWh values

    Example:
        >>> data = ConsommationVehiculeCreate(
        ...     op_id="219400801",
        ...     annee=2024,
        ...     essence={"valeur": 1000, "unit": "litre", "nombre_vehicules": 10},
        ...     diesel={"valeur": 1500, "unit": "litre", "nombre_vehicules": 12},
        ...     gaz={},  # Defaults to 0
        ...     electrique={"valeur": 5000, "unit": "kwh", "nombre_vehicules": 3},
        ... )
        >>> conso = await create_or_replace(db, "219400801", data)
        >>> conso.essence_kwh  # 1000 * 9.1 = 9100.0
        9100.0
        >>> conso.consommation_kwh_totale  # Sum of all 4
        28650.0
    """
    # 1. Delete existing (op_id, annee) if exists
    await db.execute(
        delete(ConsommationVehicule).where(
            ConsommationVehicule.op_id == op_id,
            ConsommationVehicule.annee == data.annee,
        )
    )

    # 2. Calculate kWh for all 4 energies
    essence_kwh = calculate_one_energy_kwh(data.essence, EnergieVehiculeEnum.essence)
    diesel_kwh = calculate_one_energy_kwh(data.diesel, EnergieVehiculeEnum.diesel)
    gaz_kwh = calculate_one_energy_kwh(data.gaz, EnergieVehiculeEnum.gaz)
    electrique_kwh = calculate_one_energy_kwh(
        data.electrique, EnergieVehiculeEnum.electrique
    )

    # 3. Calculate total kWh (sum of all 4)
    total_kwh = round(essence_kwh + diesel_kwh + gaz_kwh + electrique_kwh, 2)

    # 4. Create new row with all 16 columns + total
    new_conso = ConsommationVehicule(
        op_id=op_id,
        annee=data.annee,
        # Essence
        essence_valeur=data.essence.valeur,
        essence_unit=data.essence.unit,
        essence_nombre_vehicules=data.essence.nombre_vehicules,
        essence_kwh=essence_kwh,
        # Diesel
        diesel_valeur=data.diesel.valeur,
        diesel_unit=data.diesel.unit,
        diesel_nombre_vehicules=data.diesel.nombre_vehicules,
        diesel_kwh=diesel_kwh,
        # Gaz
        gaz_valeur=data.gaz.valeur,
        gaz_unit=data.gaz.unit,
        gaz_nombre_vehicules=data.gaz.nombre_vehicules,
        gaz_kwh=gaz_kwh,
        # Électrique
        electrique_valeur=data.electrique.valeur,
        electrique_unit=data.electrique.unit,
        electrique_nombre_vehicules=data.electrique.nombre_vehicules,
        electrique_kwh=electrique_kwh,
        # Total
        consommation_kwh_totale=total_kwh,
    )

    db.add(new_conso)
    await db.flush()

    # 5. Commit transaction
    await db.commit()

    # 6. Refresh to get server-generated fields
    await db.refresh(new_conso)

    # 7. Log audit
    await log_create_audit(
        entity_type=ENTITY_CONSOMMATION_VEHICULE,
        entity_id=new_conso.id,
        entity_name=f"pour l'année {new_conso.annee}",
        new_values=extract_values(new_conso),
        op_id=op_id,
        op_name=await get_op_name_by_id(db, op_id),
    )

    return new_conso


async def patch(
    db: AsyncSession,
    consumption_id: UUID,
    data: ConsommationVehiculeUpdate,
) -> ConsommationVehicule:
    """Partially update vehicle consumption.

    Updates only provided energies, others remain unchanged.
    Recalculates kWh for modified energies and total.

    Args:
        db: Async DB session
        consumption_id: UUID of consumption to update
        data: Partial update data (only provided energies updated)

    Returns:
        Updated consumption with recalculated kWh

    Raises:
        NoResultFound: If consumption_id not found

    Example:
        >>> # Update only essence and diesel, leave gaz and electrique unchanged
        >>> patch_data = ConsommationVehiculeUpdate(
        ...     essence={"valeur": 1200, "unit": "litre", "nombre_vehicules": 11},
        ...     diesel={"valeur": 1800, "unit": "litre", "nombre_vehicules": 14},
        ... )
        >>> conso = await patch(db, consumption_id, patch_data)
        >>> # essence and diesel updated, gaz and electrique unchanged
    """
    # 1. Fetch existing consumption
    stmt = select(ConsommationVehicule).where(ConsommationVehicule.id == consumption_id)
    result = await db.execute(stmt)
    conso = result.scalar_one()  # Raises NoResultFound if not exists

    # 2. Capture changes for audit using nested helper
    old_values, new_values = capture_changes_nested(
        conso,
        data.model_dump(exclude_unset=True),
        ENTITY_NESTED_FIELDS[ENTITY_CONSOMMATION_VEHICULE],
    )

    # 3. Update provided energies and recalculate their kWh
    if data.essence is not None:
        conso.essence_valeur = data.essence.valeur
        conso.essence_unit = data.essence.unit
        conso.essence_nombre_vehicules = data.essence.nombre_vehicules
        conso.essence_kwh = calculate_one_energy_kwh(
            data.essence, EnergieVehiculeEnum.essence
        )

    if data.diesel is not None:
        conso.diesel_valeur = data.diesel.valeur
        conso.diesel_unit = data.diesel.unit
        conso.diesel_nombre_vehicules = data.diesel.nombre_vehicules
        conso.diesel_kwh = calculate_one_energy_kwh(
            data.diesel, EnergieVehiculeEnum.diesel
        )

    if data.gaz is not None:
        conso.gaz_valeur = data.gaz.valeur
        conso.gaz_unit = data.gaz.unit
        conso.gaz_nombre_vehicules = data.gaz.nombre_vehicules
        conso.gaz_kwh = calculate_one_energy_kwh(data.gaz, EnergieVehiculeEnum.gaz)

    if data.electrique is not None:
        conso.electrique_valeur = data.electrique.valeur
        conso.electrique_unit = data.electrique.unit
        conso.electrique_nombre_vehicules = data.electrique.nombre_vehicules
        conso.electrique_kwh = calculate_one_energy_kwh(
            data.electrique, EnergieVehiculeEnum.electrique
        )

    # 4. Recalculate total kWh (sum of all 4, including unchanged ones)
    old_total = conso.consommation_kwh_totale
    new_total = round(
        conso.essence_kwh + conso.diesel_kwh + conso.gaz_kwh + conso.electrique_kwh, 2
    )
    if old_total != new_total:
        old_values["consommation_kwh_totale"] = old_total
        new_values["consommation_kwh_totale"] = new_total
    conso.consommation_kwh_totale = new_total

    # 5. Commit changes
    await db.commit()

    # 6. Refresh to get updated timestamps
    await db.refresh(conso)

    # 7. Log audit
    await log_update_audit(
        entity_type=ENTITY_CONSOMMATION_VEHICULE,
        entity_id=conso.id,
        entity_name=f"pour l'année {conso.annee}",
        old_values=old_values,
        new_values=new_values,
        op_id=conso.op_id,
        op_name=await get_op_name_by_id(db, conso.op_id),
    )

    return conso


async def create_or_merge(
    db: AsyncSession, data: ConsommationVehiculeSaisie
) -> tuple[ConsommationVehicule, SaisieVehiculeActionEnum]:
    """Enter the given energies for (op_id, annee) without touching the others.

    The year has a row: only the given energies are overwritten, as the PATCH
    does. The year has no row: it is created with the given energies and the
    other ones at zero, as the POST does. Unlike the POST, an energy left out
    is therefore never reset to zero.

    Args:
        db: Async DB session
        data: Row key and at least one energy

    Returns:
        The stored row and whether it was created or completed
    """
    # An energy sent as an explicit null is left out, like an omitted one
    energies = data.model_dump(
        exclude_unset=True, exclude_none=True, exclude={"op_id", "annee"}
    )
    existing = await list_by_op(db, data.op_id, data.annee)
    if existing:
        updated = await patch(
            db=db,
            consumption_id=existing[0].id,
            data=ConsommationVehiculeUpdate.model_validate(energies),
        )
        return updated, SaisieVehiculeActionEnum.completee

    created = await create_or_replace(
        db=db,
        op_id=data.op_id,
        data=ConsommationVehiculeCreate.model_validate(
            {"op_id": data.op_id, "annee": data.annee, **energies}
        ),
    )
    return created, SaisieVehiculeActionEnum.creee


async def list_by_op(
    db: AsyncSession, op_id: str, annee: int | None = None
) -> list[ConsommationVehicule]:
    """List the consumptions of an organization, optionally for one year.

    Sorted by year descending (most recent first); at most one row when
    ``annee`` is given. Shared by the JWT and partner list routes.

    Args:
        db: Async DB session
        op_id: SIREN of organization
        annee: Year filter, None for every year

    Returns:
        List of consumptions (can be empty)
    """
    stmt = select(ConsommationVehicule).where(ConsommationVehicule.op_id == op_id)
    if annee is not None:
        stmt = stmt.where(ConsommationVehicule.annee == annee)
    stmt = stmt.order_by(ConsommationVehicule.annee.desc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def delete_one(db: AsyncSession, consumption: ConsommationVehicule) -> bool:
    """Delete a consumption.

    Args:
        db: Async DB session
        consumption: ConsommationVehicule to delete (already loaded by the route)

    Returns:
        True if deleted, False if did not exist
    """
    # Capture identifying fields before the row is deleted (for audit denormalization)
    consumption_id = consumption.id
    entity_name = f"pour l'année {consumption.annee}"
    op_id = consumption.op_id
    op_name = await get_op_name_by_id(db, op_id)
    # Audit copy of the row, captured before the DELETE (IS-1278)
    old_values = extract_values(consumption)

    result = await db.execute(
        delete(ConsommationVehicule).where(ConsommationVehicule.id == consumption_id)
    )
    await db.commit()

    # Log audit
    if result.rowcount > 0:
        await log_delete_audit(
            entity_type=ENTITY_CONSOMMATION_VEHICULE,
            entity_id=consumption_id,
            entity_name=entity_name,
            old_values=old_values,
            op_id=op_id,
            op_name=op_name,
        )

    return result.rowcount > 0


async def get_consommation_vehicule_and_op_id(
    db: AsyncSession, consommation_vehicule_id: UUID
) -> tuple[ConsommationVehicule, str] | None:
    """Get consumption and its op_id for permission checking.

    Helper function for dependency injection validation.

    Args:
        db: Async DB session
        consommation_vehicule_id: UUID of consumption

    Returns:
        Tuple of (ConsommationVehicule, op_id) or None if not found
    """
    stmt = select(ConsommationVehicule, ConsommationVehicule.op_id).where(
        ConsommationVehicule.id == consommation_vehicule_id
    )

    result = await db.execute(stmt)
    try:
        consommation_vehicule, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return consommation_vehicule, op_id
