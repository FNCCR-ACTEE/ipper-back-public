"""Public lighting consumption service layer.

Business logic for public lighting consumption management.

Pattern: CREATE OR REPLACE (DELETE + INSERT) for idempotent operations.
"""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC
from app.models.consommation_eclairage_public import ConsommationEclairagePublic
from app.schemas.consommation_eclairage_public import (
    ConsommationEclairagePublicCreate,
    ConsommationEclairagePublicUpdate,
)
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_update_audit,
)
from app.services.organisme_public import get_op_name_by_id


async def create_or_replace(
    db: AsyncSession,
    op_id: str,
    data: ConsommationEclairagePublicCreate,
) -> ConsommationEclairagePublic:
    """Create or replace public lighting consumption for (op_id, annee).

    Pattern: DELETE existing + INSERT new (atomic transaction)
    - Deletes existing consumption for this year if exists
    - Creates new consumption with all fields
    - Truncates donnee_points_lumineux to 2 decimal places

    Note: This operation is idempotent. Submitting the same data multiple times
    will not create duplicate records - the existing record will be replaced.

    Args:
        db: Async DB session
        op_id: SIREN of organization (string, not UUID)
        data: Validated data

    Returns:
        New consumption record

    Example:
        >>> data = ConsommationEclairagePublicCreate(
        ...     op_id="219400801",
        ...     annee=2024,
        ...     nombre_points_lumineux=150,
        ...     donnee_points_lumineux=250.5,
        ... )
        >>> conso = await create_or_replace(db, "219400801", data)
    """
    # 1. Delete existing (op_id, annee) if exists
    await db.execute(
        delete(ConsommationEclairagePublic).where(
            ConsommationEclairagePublic.op_id == op_id,
            ConsommationEclairagePublic.annee == data.annee,
        )
    )

    # 2. Create new row
    new_conso = ConsommationEclairagePublic(
        op_id=op_id,
        annee=data.annee,
        nombre_points_lumineux=data.nombre_points_lumineux,
        donnee_points_lumineux=round(data.donnee_points_lumineux, 2),
    )

    db.add(new_conso)
    await db.flush()

    # 3. Commit transaction
    await db.commit()

    # 4. Refresh to get server-generated fields
    await db.refresh(new_conso)

    # 5. Log audit
    await log_create_audit(
        entity_type=ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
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
    data: ConsommationEclairagePublicUpdate,
) -> ConsommationEclairagePublic:
    """Partially update public lighting consumption.

    Updates only provided fields, others remain unchanged.

    Args:
        db: Async DB session
        consumption_id: UUID of consumption to update
        data: Partial update data (only provided fields updated)

    Returns:
        Updated consumption

    Raises:
        NoResultFound: If consumption_id not found

    Example:
        >>> patch_data = ConsommationEclairagePublicUpdate(
        ...     nombre_points_lumineux=160,
        ... )
        >>> conso = await patch(db, consumption_id, patch_data)
    """
    # 1. Fetch existing consumption
    stmt = select(ConsommationEclairagePublic).where(
        ConsommationEclairagePublic.id == consumption_id
    )
    result = await db.execute(stmt)
    conso = result.scalar_one()  # Raises NoResultFound if not exists

    # 2. Build the dict of provided fields and capture changes for audit
    update_data: dict = {}
    if data.nombre_points_lumineux is not None:
        update_data["nombre_points_lumineux"] = data.nombre_points_lumineux
    if data.donnee_points_lumineux is not None:
        update_data["donnee_points_lumineux"] = round(data.donnee_points_lumineux, 2)

    old_values, new_values = capture_changes(conso, update_data)

    # 3. Apply provided fields
    for field, value in update_data.items():
        setattr(conso, field, value)

    # 4. Commit changes
    await db.commit()

    # 5. Refresh to get updated timestamps
    await db.refresh(conso)

    # 6. Log audit
    await log_update_audit(
        entity_type=ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
        entity_id=conso.id,
        entity_name=f"pour l'année {conso.annee}",
        old_values=old_values,
        new_values=new_values,
        op_id=conso.op_id,
        op_name=await get_op_name_by_id(db, conso.op_id),
    )

    return conso


async def list_by_op(
    db: AsyncSession, op_id: str, annee: int | None = None
) -> list[ConsommationEclairagePublic]:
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
    stmt = select(ConsommationEclairagePublic).where(
        ConsommationEclairagePublic.op_id == op_id
    )
    if annee is not None:
        stmt = stmt.where(ConsommationEclairagePublic.annee == annee)
    stmt = stmt.order_by(ConsommationEclairagePublic.annee.desc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def delete_one(
    db: AsyncSession, consumption: ConsommationEclairagePublic
) -> bool:
    """Delete a consumption.

    Args:
        db: Async DB session
        consumption: ConsommationEclairagePublic to delete (already loaded by the route)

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
        delete(ConsommationEclairagePublic).where(
            ConsommationEclairagePublic.id == consumption_id
        )
    )
    await db.commit()

    # Log audit
    if result.rowcount > 0:
        await log_delete_audit(
            entity_type=ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC,
            entity_id=consumption_id,
            entity_name=entity_name,
            old_values=old_values,
            op_id=op_id,
            op_name=op_name,
        )

    return result.rowcount > 0


async def get_consommation_eclairage_public_and_op_id(
    db: AsyncSession, consumption_id: UUID
) -> tuple[ConsommationEclairagePublic, str] | None:
    """Get consumption and its op_id for permission checking.

    Helper function for dependency injection validation.

    Args:
        db: Async DB session
        consumption_id: UUID of consumption

    Returns:
        Tuple of (ConsommationEclairagePublic, op_id) or None if not found
    """
    stmt = select(ConsommationEclairagePublic, ConsommationEclairagePublic.op_id).where(
        ConsommationEclairagePublic.id == consumption_id
    )

    result = await db.execute(stmt)
    try:
        consumption, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return consumption, op_id
