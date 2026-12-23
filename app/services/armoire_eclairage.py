"""Public lighting armoires (armoire d'éclairage public).

An armoire is attached to a PDL whose ``type_rattachement`` is
``armoire_eclairage`` through ``pdl.armoire_id``. It is only created when the
user enters a name or an address, and is deleted once no PDL points at it.

The row helpers (``attach_new_armoire``, ``detach_armoire``) never commit: the
callers group them with the PDL changes in a single transaction, then log the
audit with ``log_armoire_*`` once committed (audit never blocks the business
change).
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.audit import ENTITY_ARMOIRE_ECLAIRAGE
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.exceptions.armoire_eclairage import (
    ArmoireDejaPresenteError,
    ArmoirePdlNonEclairageError,
    ArmoireVideError,
)
from app.exceptions.pdl import PDLNotFoundError
from app.models.armoire_eclairage import ArmoireEclairage
from app.models.pdl import PDL
from app.schemas.adresse import AdresseResponse
from app.schemas.armoire_eclairage import (
    ArmoireEclairageCreate,
    ArmoireEclairageResponse,
    ArmoireEclairageUpdate,
)
from app.services.adresse import get_or_create_adresse
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_update_audit,
    pdl_parent_audit_kwargs,
)
from app.services.organisme_public import get_op_name_by_id


async def get_armoire_and_op_id(
    db: AsyncSession, armoire_id: UUID
) -> tuple[ArmoireEclairage, str] | None:
    """Load an armoire with its OP id (authorization registry getter)."""
    stmt = select(ArmoireEclairage, ArmoireEclairage.op_id).where(
        ArmoireEclairage.id == armoire_id
    )
    try:
        armoire, op_id = (await db.execute(stmt)).one()
    except NoResultFound:
        return None
    return armoire, op_id


async def get_armoire(db: AsyncSession, armoire_id: UUID) -> ArmoireEclairage | None:
    """Load an armoire with its address and its PDLs."""
    stmt = (
        select(ArmoireEclairage)
        .options(
            selectinload(ArmoireEclairage.adresse_principale),
            selectinload(ArmoireEclairage.pdls),
        )
        .where(ArmoireEclairage.id == armoire_id)
    )
    return (await db.execute(stmt)).scalars().first()


def build_armoire_response(
    armoire: ArmoireEclairage | None,
) -> ArmoireEclairageResponse | None:
    """Response of an armoire loaded with its address, ``None`` without armoire."""
    if armoire is None:
        return None
    adresse = armoire.adresse_principale
    return ArmoireEclairageResponse(
        id=armoire.id,
        nom=armoire.nom,
        adresse_principale=AdresseResponse.model_validate(adresse)
        if adresse is not None
        else None,
    )


def _armoire_name(armoire: ArmoireEclairage) -> str:
    return armoire.nom or armoire.adresse_principale_id or str(armoire.id)


async def attach_new_armoire(
    db: AsyncSession, pdl: PDL, data: ArmoireEclairageCreate
) -> ArmoireEclairage:
    """Create an armoire and attach it to ``pdl`` (flushed, not committed).

    The BAN address is resolved like a site's one: local cache first, then the
    referentiel.
    """
    if data.adresse_principale is not None:
        await get_or_create_adresse(db, data.adresse_principale)
    armoire = ArmoireEclairage(
        op_id=pdl.op_id,
        nom=data.nom,
        adresse_principale_id=data.adresse_principale,
    )
    db.add(armoire)
    await db.flush()
    pdl.armoire_id = armoire.id
    return armoire


async def detach_armoire(db: AsyncSession, pdl: PDL) -> ArmoireEclairage | None:
    """Detach the armoire of ``pdl`` and delete it when no other PDL uses it
    (flushed, not committed).

    Returns the deleted armoire (its attributes stay readable for the audit),
    ``None`` when the PDL had none or the armoire is still used.
    """
    if pdl.armoire_id is None:
        return None
    armoire = await db.get(ArmoireEclairage, pdl.armoire_id)
    pdl.armoire_id = None
    await db.flush()
    if armoire is None:
        return None
    still_used = await db.scalar(
        select(func.count()).select_from(PDL).where(PDL.armoire_id == armoire.id)
    )
    if still_used:
        return None
    await db.delete(armoire)
    await db.flush()
    return armoire


async def log_armoire_created(
    db: AsyncSession, armoire: ArmoireEclairage, pdl: PDL
) -> None:
    await log_create_audit(
        entity_type=ENTITY_ARMOIRE_ECLAIRAGE,
        entity_id=armoire.id,
        entity_name=_armoire_name(armoire),
        new_values=extract_values(armoire),
        op_name=await get_op_name_by_id(db, str(pdl.op_id)),
        **pdl_parent_audit_kwargs(pdl),
    )


async def log_armoire_deleted(
    db: AsyncSession, armoire_id: UUID, old_values: dict, name: str, pdl: PDL
) -> None:
    await log_delete_audit(
        entity_type=ENTITY_ARMOIRE_ECLAIRAGE,
        entity_id=armoire_id,
        entity_name=name,
        old_values=old_values,
        op_name=await get_op_name_by_id(db, str(pdl.op_id)),
        **pdl_parent_audit_kwargs(pdl),
    )


def snapshot_armoire(armoire: ArmoireEclairage) -> tuple[UUID, dict, str]:
    """Id, audit values and display name of an armoire, captured before its
    deletion (the instance is no longer refreshable once committed)."""
    return armoire.id, extract_values(armoire), _armoire_name(armoire)


async def create_armoire_for_pdl(
    db: AsyncSession, pdl_id: UUID, data: ArmoireEclairageCreate
) -> ArmoireEclairage:
    """Give an armoire to a public lighting PDL that has none (committed and
    audited)."""
    pdl = await db.get(PDL, pdl_id)
    if pdl is None:
        raise PDLNotFoundError(pdl_id)
    if pdl.type_rattachement != TypeRattachementPDLEnum.armoire_eclairage:
        raise ArmoirePdlNonEclairageError(pdl.id)
    if pdl.armoire_id is not None:
        raise ArmoireDejaPresenteError(pdl.id, pdl.armoire_id)

    armoire = await attach_new_armoire(db, pdl, data)
    await db.commit()
    await log_armoire_created(db, armoire, pdl)
    return armoire


async def update_armoire(
    db: AsyncSession, armoire: ArmoireEclairage, patch: ArmoireEclairageUpdate
) -> ArmoireEclairage:
    """Update the name and/or the address of an armoire (committed and audited).

    Only the sent fields change; the armoire must keep a name or an address.
    """
    data = patch.model_dump(exclude_unset=True)
    if "adresse_principale" in data:
        data["adresse_principale_id"] = data.pop("adresse_principale")

    nom = data.get("nom", armoire.nom)
    adresse_id = data.get("adresse_principale_id", armoire.adresse_principale_id)
    if nom is None and adresse_id is None:
        raise ArmoireVideError()

    if data.get("adresse_principale_id") is not None:
        await get_or_create_adresse(db, data["adresse_principale_id"])

    old_values, new_values = capture_changes(armoire, data)
    for field, value in data.items():
        setattr(armoire, field, value)
    await db.commit()
    db.expire(armoire, ["adresse_principale"])

    pdl = (
        (await db.execute(select(PDL).where(PDL.armoire_id == armoire.id)))
        .scalars()
        .first()
    )
    await log_update_audit(
        entity_type=ENTITY_ARMOIRE_ECLAIRAGE,
        entity_id=armoire.id,
        entity_name=_armoire_name(armoire),
        old_values=old_values,
        new_values=new_values,
        op_name=await get_op_name_by_id(db, str(armoire.op_id)),
        **(pdl_parent_audit_kwargs(pdl) or {"op_id": str(armoire.op_id)}),
    )
    return armoire
