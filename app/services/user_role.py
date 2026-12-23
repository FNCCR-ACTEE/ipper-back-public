from collections.abc import Iterable, Sequence
from dataclasses import (
    dataclass,
    field as dataclass_field,
)
import logging
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from starlette.status import HTTP_404_NOT_FOUND, HTTP_422_UNPROCESSABLE_CONTENT

from app.constants.audit import ENTITY_USER_ROLE
from app.enums.role import GLOBAL_ROLES, RoleEnum
from app.exceptions.user import UserNotFoundError
from app.exceptions.user_role import (
    GlobalRoleWithOpIdError,
    OpRoleWithoutOpIdError,
    UserRoleConflictError,
    UserRoleNotFoundError,
)
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.models.user import User
from app.models.user_role import UserRole
from app.ressources.string import (
    ACCES_UTILISATEUR_PAS_DANS_LA_BASE,
    ROLE_DEJA_EXISTANT,
    UTILISATEUR_NON_TROUVE_ID,
)
from app.schemas.user import UserUpdate
from app.schemas.user_role import (
    RoleAssignmentRequest,
    UserRoleBase,
    UserRoleCreate,
    UserRolesFlatResponse,
    UserRolesResponse,
    UserRoleUpdate,
)
from app.services.audit.helper import (
    log_create_audit,
    log_delete_audit,
    log_update_audit,
)
from app.services.organisme_public import (
    get_all_descendant_op_ids,
    get_ancestor_closure,
    get_descendant_ids_of_many,
    get_op_by_siren_or_raise404,
    get_op_name_by_id,
    is_op_perimeter_confirmed,
)
from app.services.user import (
    get_user_by_id,
)
from app.services.user_op_favorite import (
    delete_favorites_for_unauthorized_ops,
    delete_favorites_on_lost_roles,
)
from app.utils.tree_builder import build_op_tree_from_roles
from app.utils.user import user_display_name


logger = logging.getLogger(__name__)


def _op_admin_user_ids(op_id: str, *, direct_only: bool = False) -> Select[tuple[UUID]]:
    """Select the ids of the users holding the admin role on an OP.

    Single definition of "administrator of the OP": every ``admin`` role row on
    the OP, inherited ones included unless ``direct_only`` is set.
    """
    stmt = select(UserRole.user_id).where(
        UserRole.op_id == op_id, UserRole.role == RoleEnum.admin
    )
    if direct_only:
        stmt = stmt.where(UserRole.is_inherited.is_(False))
    return stmt


async def get_active_admins_by_op_id(
    db: AsyncSession, op_id: str, *, direct_only: bool = False
) -> list[User]:
    """Return the active administrators of an OP, sorted by name.

    Sorted by last then first name, case-insensitively. Counts every ``admin``
    role row on the OP, inherited ones included unless ``direct_only`` is set.
    Global roles (``ipper_admin``, ``ipper_editor``) are not administrators of
    the OP.

    ``direct_only`` is the rule of the screens about the team of the OP itself
    (admin proposition, declaration status, admins notification), in line with
    ``get_active_team_by_op_id``: an administrator inherited from a parent OP
    is not an administrator of the team.

    Args:
        db: Database session
        op_id: SIREN of the OP
        direct_only: Leave out the administrators inherited from a parent OP

    Returns:
        Active users holding the admin role on the OP
    """
    admin_ids = _op_admin_user_ids(op_id, direct_only=direct_only)
    stmt = (
        select(User)
        .where(User.id.in_(admin_ids), User.is_active.is_(True))
        .order_by(func.lower(User.nom), func.lower(User.prenom), User.id)
    )
    return list((await db.scalars(stmt)).all())


async def get_active_team_by_op_id(
    db: AsyncSession, op_id: str
) -> list[tuple[str | None, str | None, bool]]:
    """Return the active users holding a direct role on an OP, sorted by name.

    Counts the direct role rows only, one entry per user: a user whose roles on
    the OP are all inherited from a parent is not a member of its team. The
    admin flag follows the same rule, so a member holding the admin role only
    by inheritance is not flagged: the flagged users are the administrators of
    ``get_active_admins_by_op_id`` with ``direct_only``. Users holding only a
    global role are not members of the OP.

    Args:
        db: Database session
        op_id: SIREN of the OP

    Returns:
        ``(prenom, nom, is_admin)`` for each active member, without limit
    """
    member_ids = select(UserRole.user_id).where(
        UserRole.op_id == op_id, UserRole.is_inherited.is_(False)
    )
    admin_ids = _op_admin_user_ids(op_id, direct_only=True)
    stmt = (
        select(User.prenom, User.nom, User.id.in_(admin_ids).label("is_admin"))
        .where(User.id.in_(member_ids), User.is_active.is_(True))
        .order_by(func.lower(User.nom), func.lower(User.prenom), User.id)
    )
    return [(row.prenom, row.nom, row.is_admin) for row in await db.execute(stmt)]


def _validate_role_op_coherence(role: RoleEnum, op_id: str | None) -> None:
    """Validate that global roles have no opId and OP roles have one."""
    if role in GLOBAL_ROLES and op_id is not None:
        raise GlobalRoleWithOpIdError(role=role.value)
    if role not in GLOBAL_ROLES and op_id is None:
        raise OpRoleWithoutOpIdError(role=role.value)


def _role_values(role: RoleEnum | str, op_id: str | None, is_inherited: bool) -> dict:
    """Audited representation of one role row (``role`` may come from the DB
    as a plain string)."""
    return {
        "role": getattr(role, "value", role),
        "op_id": op_id,
        "is_inherited": bool(is_inherited),
    }


async def _log_role_change(
    db: AsyncSession,
    user: User,
    op_id: str | None,
    old_values: dict | None,
    new_values: dict | None,
) -> None:
    """Audit one change of the rights of ``user`` on ``op_id`` (None = global).

    The audited entity is the user whose rights change (the actor is the
    request context user) and the event is attached to the OP of the role.
    CREATE without ``old_values``, DELETE without ``new_values``, UPDATE
    otherwise; an update that changes nothing writes nothing.
    """
    kwargs = {
        "entity_type": ENTITY_USER_ROLE,
        "entity_id": cast(UUID, user.id),
        "entity_name": user_display_name(user),
        "op_id": op_id,
        "op_name": await get_op_name_by_id(db, op_id) if op_id else None,
    }
    if old_values is None:
        await log_create_audit(new_values=new_values, **kwargs)
    elif new_values is None:
        await log_delete_audit(old_values=old_values, **kwargs)
    elif old_values != new_values:
        await log_update_audit(old_values=old_values, new_values=new_values, **kwargs)


async def create_user_role(
    user_id: UUID,
    role_data: UserRoleCreate,
    db: AsyncSession,
    cascade_to_descendants: bool = False,
) -> UserRoleBase:
    """
    Crée un nouveau rôle utilisateur pour un OP donné.

    Comportements particuliers quand un rôle existe déjà pour cet OP :
    - Même rôle direct existant → idempotent : le rôle existant est retourné.
    - Rôle hérité existant → promotion : il est remplacé par le rôle direct
      demandé (is_inherited=False), sans conflit.
    - Rôle direct différent existant → conflit 409 (utiliser PATCH).

    Args:
        user_id (UUID): ID de l'utilisateur.
        role_data (UserRoleCreate): Schéma contenant op_id et role.
        db (AsyncSession): Session SQLAlchemy async.
        cascade_to_descendants (bool): If True, propagate role to all descendant OPs.

    Returns:
        UserRoleBase: Le rôle créé, promu ou existant (si idempotent).

    Raises:
        UserNotFoundError (404): Si l'utilisateur n'existe pas.
        OrganismePublicNotFoundError (404): Si l'organisme public n'existe pas.
        UserRoleConflictError (409): Si l'utilisateur possède déjà un rôle direct
            différent pour cet OP. Utilisez l'endpoint PATCH pour le mettre à jour.
    """
    # Vérifier que l'utilisateur existe
    user: User = await get_user_by_id(
        user_id=user_id,
        db=db,
        error_status=HTTP_404_NOT_FOUND,
        error_message=UTILISATEUR_NON_TROUVE_ID.format(user_id=user_id),
    )

    # Valider la cohérence op_id / rôle
    _validate_role_op_coherence(role_data.role, role_data.op_id)
    if role_data.op_id is not None:
        await get_op_by_siren_or_raise404(db=db, siren=role_data.op_id)

    user_id = cast(UUID, user.id)

    # Vérifier si un rôle existe déjà pour cet utilisateur et cet OP
    existing_role = await get_user_role_by_user_and_op(
        user_id=user_id, op_id=role_data.op_id, db=db
    )
    if existing_role:
        # role is stored as VARCHAR, so SQLAlchemy returns a plain str on load.
        # Normalize to RoleEnum before any enum-specific access (.value, etc.).
        existing_role_enum = RoleEnum(existing_role.role)

        # Idempotent: same direct role already exists → return it unchanged.
        if existing_role_enum == role_data.role and not existing_role.is_inherited:
            logger.info(
                ROLE_DEJA_EXISTANT.format(
                    user_id=user_id, user_role=existing_role.role, op_id=role_data.op_id
                )
            )
            return UserRoleBase.model_validate(existing_role)

        # Promote an inherited role to a direct one: the admin explicitly assigns
        # a role on an OP the user only had through inheritance. Replace in place
        # (is_inherited=False) instead of raising a conflict.
        if existing_role.is_inherited:
            existing_role.role = role_data.role  # type: ignore[assignment]
            existing_role.is_inherited = False  # type: ignore[assignment]
            await db.commit()
            await db.refresh(existing_role)
            await _log_role_change(
                db,
                user,
                role_data.op_id,
                _role_values(existing_role_enum, role_data.op_id, True),
                _role_values(role_data.role, role_data.op_id, False),
            )
            return UserRoleBase.model_validate(existing_role)

        # A different DIRECT role already exists → real conflict (409, use PATCH).
        logger.warning(
            f"Conflit : le membre {user_id} possède déjà le rôle "
            f"'{existing_role_enum.value}' pour l'OP {role_data.op_id}, "
            f"impossible de créer le rôle '{role_data.role.value}'"
        )
        raise UserRoleConflictError(
            user_id=user_id,
            existing_role=existing_role_enum.value,
            requested_role=role_data.role.value,
            op_id=role_data.op_id,
        )

    # Créer le nouveau rôle
    user_role = UserRole(user_id=user_id, op_id=role_data.op_id, role=role_data.role)
    db.add(user_role)

    # Cascade to all descendants if requested
    if cascade_to_descendants and role_data.op_id is not None:
        descendant_ids = await get_all_descendant_op_ids(db, role_data.op_id)
        if descendant_ids:
            # Remove existing inherited roles (explicit roles are preserved)
            await db.execute(
                delete(UserRole).where(
                    and_(
                        UserRole.user_id == user_id,
                        UserRole.op_id.in_(descendant_ids),
                        UserRole.is_inherited.is_(True),
                    )
                )
            )
            # Find which descendants still have an explicit role (skip those)
            explicit_result = await db.execute(
                select(UserRole.op_id).where(
                    and_(
                        UserRole.user_id == user_id,
                        UserRole.op_id.in_(descendant_ids),
                    )
                )
            )
            explicit_op_ids = set(explicit_result.scalars().all())

            # Defensive dedup: even though get_all_descendant_op_ids already
            # returns unique IDs, guard against re-inserting the same
            # (user, op, role) within this unit of work — a duplicate would
            # violate uq_user_op_role_user_op_role at commit time.
            seen_op_ids: set[str] = set()
            for descendant_op_id in descendant_ids:
                if (
                    descendant_op_id in explicit_op_ids
                    or descendant_op_id in seen_op_ids
                ):
                    continue
                seen_op_ids.add(descendant_op_id)
                db.add(
                    UserRole(
                        user_id=user_id,
                        op_id=descendant_op_id,
                        role=role_data.role,
                        is_inherited=True,
                    )
                )
            logger.info(
                f"Cascaded role '{role_data.role}' to {len(descendant_ids)} "
                f"descendants for OP {role_data.op_id}"
            )

    await db.commit()
    await db.refresh(user_role)
    # Only the direct role is audited: the cascaded inherited rows are its effect.
    await _log_role_change(
        db,
        user,
        role_data.op_id,
        None,
        _role_values(role_data.role, role_data.op_id, False),
    )

    return UserRoleBase.model_validate(user_role)


async def update_user_role(
    user_id: UUID,
    op_id: str | None,
    role_data: UserRoleUpdate,
    db: AsyncSession,
    cascade_to_descendants: bool = False,
) -> UserRoleBase:
    """
    Met à jour un rôle utilisateur existant.

    Args:
        user_id (UUID): ID de l'utilisateur.
        op_id (str): ID de l'organisme public (SIREN).
        role_data (UserRoleUpdate): Schéma contenant le nouveau rôle.
        db (AsyncSession): Session SQLAlchemy async.
        cascade_to_descendants (bool): If True, propagate to all descendants recursively.

    Returns:
        UserRoleBase: Le rôle mis à jour.

    Raises:
        UserRoleNotFoundError 404: Si le rôle n'existe pas.
        GlobalRoleWithOpIdError 422: Si un rôle global est demandé sur un OP.
        OpRoleWithoutOpIdError 422: Si un rôle d'OP est demandé sans opId.
    """
    user_role = await get_user_role_by_user_and_op(user_id=user_id, op_id=op_id, db=db)

    if not user_role:
        raise UserRoleNotFoundError(user_id=user_id, op_id=op_id)

    # Valider la cohérence op_id / rôle AVANT toute écriture. Sans ce contrôle,
    # un admin d'OP pouvait stocker un rôle global (ipper_admin) sur une ligne
    # liée à son OP : le moteur de permissions indexe les rôles globaux sur le
    # nom du rôle, la ligne devenait donc "global" et accordait un accès
    # d'administration à toute la plateforme (élévation de privilèges).
    _validate_role_op_coherence(role_data.role, op_id)
    old_values = _role_values(user_role.role, op_id, user_role.is_inherited)

    # Mettre à jour le rôle. Un PATCH explicite pose un rôle direct : si le rôle
    # était hérité, il devient direct (is_inherited=False), faute de quoi il
    # resterait filtré par les écrans parentsOnly et "disparaîtrait".
    user_role.role = role_data.role  # type: ignore
    user_role.is_inherited = False  # type: ignore

    # Cascade: propagate to inherited descendants
    if cascade_to_descendants:
        updated_descendants = await _cascade_role_change_recursive(
            db, user_id, op_id, role_data.role
        )
        if updated_descendants:
            logger.info(
                f"Cascaded role change to {updated_descendants} descendants for OP {op_id}"
            )

    await db.commit()
    await db.refresh(user_role)
    user = await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)
    await _log_role_change(
        db, user, op_id, old_values, _role_values(role_data.role, op_id, False)
    )

    return UserRoleBase.model_validate(user_role)


async def get_user_role_by_user_and_op(
    user_id: UUID, op_id: str, db: AsyncSession
) -> UserRole | None:
    """
    Récupère un lien UserRole pour un utilisateur et un organisme public donnés.

    Args:
        user_id (UUID): ID de l'utilisateur.
        op_id (str): ID de l'organisme public (SIREN).
        db (AsyncSession): Session SQLAlchemy async.

    Returns:
        Optional[UserRole]: Lien UserRole s’il existe, sinon None.
    """
    stmt = select(UserRole).where(UserRole.user_id == user_id, UserRole.op_id == op_id)
    query_result = await db.execute(stmt)
    user_role: UserRole | None = query_result.scalars().first()
    return user_role


async def delete_user_role_by_op_and_role(
    db: AsyncSession,
    user_id: UUID,
    op_id: str | None,
    role: RoleEnum,
    cascade_to_descendants: bool = False,
) -> None:
    """Delete a user role, optionally cascading to all descendants.

    Args:
        db: AsyncSession
        user_id: UUID of the user
        op_id: SIREN of the OP
        role: Role to delete
        cascade_to_descendants: If True, remove all descendant roles recursively
    """
    if cascade_to_descendants:
        removed = await _cascade_role_removal_recursive(db, user_id, op_id)
        if removed:
            logger.info(f"Cascade-removed {removed} descendant roles for OP {op_id}")

    stmt = (
        delete(UserRole)
        .where(
            and_(
                UserRole.user_id == user_id,
                UserRole.op_id == op_id,
                UserRole.role == role,
            )
        )
        .returning(UserRole.is_inherited)
    )
    deleted = (await db.execute(stmt)).first()
    if deleted is None:
        raise UserRoleNotFoundError(user_id=user_id, op_id=op_id)
    await db.commit()

    # Clean up favorites for OPs the user no longer has access to
    await delete_favorites_for_unauthorized_ops(db, user_id)

    # The row explicitly targeted by the admin is audited even when it was
    # inherited: removing it is a deliberate gesture, unlike the inherited rows
    # recomputed by a cascade or a sync, which are never audited.
    user = await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)
    await _log_role_change(
        db, user, op_id, _role_values(role, op_id, deleted.is_inherited), None
    )


async def _cascade_role_change_recursive(
    db: AsyncSession, user_id: UUID, parent_op_id: str, new_role: RoleEnum
) -> int:
    """Propagate role change to all inherited descendants recursively.

    When a parent OP's role changes, update all descendants with inherited=True
    to the new role. Descendants with inherited=False (overrides) are NOT touched.

    Returns:
        Number of descendant roles updated
    """
    descendant_ids = await get_all_descendant_op_ids(db, parent_op_id)
    if not descendant_ids:
        return 0

    stmt = (
        update(UserRole)
        .where(
            and_(
                UserRole.user_id == user_id,
                UserRole.op_id.in_(descendant_ids),
                UserRole.is_inherited.is_(True),
            )
        )
        .values(role=new_role)
    )
    result = await db.execute(stmt)
    return result.rowcount


async def _cascade_role_removal_recursive(
    db: AsyncSession, user_id: UUID, parent_op_id: str
) -> int:
    """Remove inherited descendant roles recursively.

    Only removes roles with is_inherited=True. Explicit roles
    (is_inherited=False) are preserved — they were assigned manually.

    Returns:
        Number of descendant roles removed
    """
    descendant_ids = await get_all_descendant_op_ids(db, parent_op_id)
    if not descendant_ids:
        return 0

    stmt = delete(UserRole).where(
        and_(
            UserRole.user_id == user_id,
            UserRole.op_id.in_(descendant_ids),
            UserRole.is_inherited.is_(True),
        )
    )
    result = await db.execute(stmt)
    return result.rowcount


async def update_user(
    user_id: UUID,
    user_update: UserUpdate,
    db: AsyncSession,
) -> User:
    """Update user fields (no role management — use /user-roles endpoints)."""
    user = await get_user_by_id(user_id=user_id, db=db)

    for field, value in user_update.model_dump(exclude_unset=True).items():
        setattr(user, field, value)

    await db.commit()
    await db.refresh(user)
    return user


async def _find_op_ids_by_sirens(db: AsyncSession, sirens: Sequence[str]) -> list[str]:
    """
    Renvoie la liste des IDs d'OrganismePublic dont le siren ∈ sirens.
    Note: Since id IS the SIREN, this function now returns the same values as input.
    """
    if not sirens:
        return []
    stmt = select(OrganismePublic.id).where(OrganismePublic.id.in_(sirens))
    res = await db.execute(stmt)
    return list(res.scalars().all())


async def _upsert_roles(
    db: AsyncSession,
    user_id: UUID,
    role_assignments: list[tuple[str, RoleEnum, bool]],
) -> int:
    """Upsert multiple role assignments in bulk.

    Args:
        db: AsyncSession
        user_id: UUID of the user
        role_assignments: List of tuples (op_id, role, inherited)

    Returns:
        Number of records inserted/updated
    """
    if not role_assignments:
        return 0

    # Delete existing roles for the target OPs, then insert new ones
    target_op_ids = [op_id for op_id, _, _ in role_assignments if op_id is not None]
    if target_op_ids:
        await db.execute(
            delete(UserRole).where(
                and_(
                    UserRole.user_id == user_id,
                    UserRole.op_id.in_(target_op_ids),
                )
            )
        )

    # Handle global roles (op_id=None): delete existing global roles before reinserting
    has_global = any(op_id is None for op_id, _, _ in role_assignments)
    if has_global:
        await db.execute(
            delete(UserRole).where(
                and_(
                    UserRole.user_id == user_id,
                    UserRole.op_id.is_(None),
                )
            )
        )

    # One bulk INSERT (batched by SQLAlchemy's "insertmanyvalues") rather than
    # one ORM object per role: the unit of work would flush thousands of
    # cascaded roles one statement at a time.
    rows = [
        {
            "user_id": user_id,
            "op_id": op_id,
            "role": RoleEnum(role).value,
            "is_inherited": is_inherited,
        }
        for op_id, role, is_inherited in role_assignments
    ]
    await db.execute(insert(UserRole), rows)
    return len(role_assignments)


async def activate_user(db: AsyncSession, user_id: UUID) -> None:
    """
    Active l'utilisateur (is_active=True) pour l'ID donné.
    """
    user = await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)
    if not getattr(user, "is_active", None):
        setattr(user, "is_active", True)
        # Le commit sera fait à la fin de attach_editor_roles_by_siren
        await db.flush()


async def load_user_with_roles_and_opdetail(db: AsyncSession, user_id: UUID) -> User:
    stmt = (
        select(User)
        .options(selectinload(User.roles).selectinload(UserRole.organisme_public))
        .where(User.id == user_id)
        .execution_options(populate_existing=True)
    )
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise UserNotFoundError(
            message=ACCES_UTILISATEUR_PAS_DANS_LA_BASE, status_code=HTTP_404_NOT_FOUND
        )
    return user


def _validate_proconnect_siren_match(
    user_siret: str | None,
    op: OrganismePublic | None,
    op_id: str,
) -> None:
    """Validate ProConnect SIRET matches OP SIREN (first-connection mode).

    Args:
        user_siret: User's ProConnect SIRET
        op: OrganismePublic to validate against
        op_id: OP ID for error messages

    Raises:
        HTTPException 422: If validation fails (missing SIRET, missing SIREN, or no match)
    """
    if not user_siret:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Le SIRET ProConnect est requis pour l'activation du compte",
        )
    if not op or not op.siren:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"L'organisme {op_id} n'a pas de SIREN",
        )
    if not str(user_siret).startswith(op.siren):
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Votre SIRET ProConnect ({user_siret}) ne correspond pas "
            f"au SIREN de l'organisme {op.nom} ({op.siren})",
        )


async def attach_user_to_op_first_connection(
    db: AsyncSession,
    user: User,
    role_choice: RoleAssignmentRequest,
) -> None:
    """Attach user during first connection with strict SIREN validation.

    First-connection specific behavior:
    - User's ProConnect SIRET MUST match OP's SIREN (validation 422 if not)
    - The role propagates to every descendant OP (is_inherited=True) only when
      requested and once the perimeter of the OP is confirmed; until then the
      user gets the OP alone and the perimeter declaration opens the children
    - Used when user activates their account for the first time

    The caller provides the already-loaded user and reloads the roles it
    needs afterwards: nothing is re-read here.

    Args:
        db: AsyncSession
        user: The user completing the first connection
        role_choice: Single role choice (op_id, role)

    Raises:
        OrganismePublicNotFoundError: If OP doesn't exist
        HTTPException 422: If ProConnect SIRET doesn't match OP SIREN
    """
    user_siret = getattr(user, "proconnect_siret", None)

    # 1. Validate OP exists
    op = await get_op_by_siren_or_raise404(db=db, siren=role_choice.op_id)

    # 2. STRICT validation: SIRET must match SIREN
    _validate_proconnect_siren_match(user_siret, op, role_choice.op_id)

    # 3. The member collectivities stay closed until the perimeter of the OP
    # is confirmed, whatever the client asks.
    if role_choice.cascade_to_descendants and not await is_op_perimeter_confirmed(
        db, role_choice.op_id
    ):
        role_choice = role_choice.model_copy(update={"cascade_to_descendants": False})

    # 4. Build role assignments honoring cascade_to_descendants: the role
    # propagates recursively to all descendants (is_inherited=True).
    role_assignments = await _build_assignments_with_cascade(db, [role_choice])

    # 5. Bulk upsert
    await _upsert_roles(db, user.id, role_assignments)
    await db.commit()


async def _build_assignments_with_cascade(
    db: AsyncSession,
    role_choices: list[RoleAssignmentRequest],
) -> list[tuple[str | None, RoleEnum, bool]]:
    """Build (op_id, role, is_inherited) assignments honoring per-item cascade.

    For each RoleAssignmentRequest with cascade_to_descendants=True and an op_id, all
    recursive descendants are added with the same role, marked is_inherited=True.
    Explicit choices in the payload always win over inherited ones (closer
    explicit cuts the chain), mirroring build_desired_state / sync_user_roles.

    Args:
        db: AsyncSession
        role_choices: List of role choices from the request payload.

    Returns:
        Flat list of (op_id, role, is_inherited) ready for _upsert_roles.
    """
    # Pre-fetch recursive descendants for every cascading item with an op_id
    descendant_map: dict[str, list[str]] = {}
    for choice in role_choices:
        if choice.cascade_to_descendants and choice.op_id is not None:
            descendant_map[choice.op_id] = await get_all_descendant_op_ids(
                db, choice.op_id
            )

    desired = build_desired_state(role_choices, descendant_map)
    return [(entry.op_id, entry.role, entry.is_inherited) for entry in desired.values()]


async def attach_user_to_ops_batch(
    db: AsyncSession,
    user_id: UUID,
    role_choices: list[RoleAssignmentRequest],
) -> User:
    """Attach user to multiple OPs (batch operation by admin).

    Admin batch operation behavior:
    - NO SIRET validation (authorization already checked in controller)
    - Can be used by Super Admin (any OP) or OP Admin (their OPs only)
    - Honors per-item cascade_to_descendants (default True): cascading items
      propagate their role recursively to all descendant OPs (is_inherited=True).

    Args:
        db: AsyncSession
        user_id: UUID of the user
        role_choices: List of role choices (op_id, role, cascade_to_descendants)

    Returns:
        User with roles loaded

    Raises:
        OrganismePublicNotFoundError: If any OP doesn't exist
        UserNotFoundError: If user doesn't exist
    """
    # 1. Validate user exists
    await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)

    # 2. Validate all OPs exist (skip global roles which have no opId)
    for choice in role_choices:
        if choice.op_id is not None:
            await get_op_by_siren_or_raise404(db=db, siren=choice.op_id)

    # 3. Build assignments including recursive descendants for cascading items
    role_assignments = await _build_assignments_with_cascade(db, role_choices)

    # 4. Bulk upsert
    await _upsert_roles(db, user_id, role_assignments)
    await db.commit()

    # 5. Return user with roles
    return await load_user_with_roles_and_opdetail(db, user_id)


async def _load_user_roles(
    db: AsyncSession, user_id: UUID, parents_only: bool = False
) -> list[UserRole]:
    """Load user roles from DB with optional parents_only filter.

    Args:
        db: AsyncSession
        user_id: UUID of the user
        parents_only: If True, only return direct roles (is_inherited=False)
    """
    # Existence check only: loading the user with all its roles and their OP
    # just to raise a 404 would read the whole role set a second time.
    if await db.scalar(select(User.id).where(User.id == user_id)) is None:
        raise UserNotFoundError(
            message=ACCES_UTILISATEUR_PAS_DANS_LA_BASE, status_code=HTTP_404_NOT_FOUND
        )

    # joinedload rather than selectinload: the OP detail travels with the roles
    # in one statement instead of one lookup per chunk of 500 OP ids.
    stmt = (
        select(UserRole)
        .where(UserRole.user_id == user_id)
        .options(joinedload(UserRole.organisme_public))
        .execution_options(populate_existing=True)
    )
    if parents_only:
        stmt = stmt.where(UserRole.is_inherited.is_(False))

    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _load_parent_child_edges(
    db: AsyncSession, op_ids: Sequence[str]
) -> dict[str, list[str]]:
    """Load parent-child edges for a set of OPs in a single query.

    Returns a {child_op_id: [parent_op_ids]} mapping restricted to edges where
    BOTH endpoints are within ``op_ids`` (the user's role scope). This replaces
    navigating the ORM ``OrganismePublic.parents`` relationship, which triggers
    async lazy-loads outside the session context (MissingGreenlet) at large
    role volumes.

    Args:
        db: AsyncSession
        op_ids: OP ids (SIREN strings) within the user's role scope.

    Returns:
        Dict mapping each child op_id to its list of parent op_ids (within scope).
    """
    op_id_set = {op_id for op_id in op_ids if op_id is not None}
    # An edge needs two distinct endpoints both in scope: with fewer than two
    # OPs there can be no parent-child relationship, so skip the query.
    if len(op_id_set) < 2:
        return {}

    stmt = select(
        OrganismePublicParent.child_id, OrganismePublicParent.parent_id
    ).where(
        OrganismePublicParent.child_id.in_(op_id_set),
        OrganismePublicParent.parent_id.in_(op_id_set),
    )
    result = await db.execute(stmt)

    edges: dict[str, list[str]] = {}
    for child_id, parent_id in result.all():
        edges.setdefault(child_id, []).append(parent_id)
    return edges


async def get_user_roles(
    db: AsyncSession,
    user_id: UUID,
    parents_only: bool = False,
    response_format: str = "flat",
    child_under_first_parent_only: bool = True,
) -> UserRolesResponse | UserRolesFlatResponse:
    """Retrieve user roles in flat or tree format.

    Args:
        db: AsyncSession
        user_id: UUID of the user
        parents_only: If True, only direct roles (is_inherited=False)
        response_format: "flat" for list, "tree" for hierarchical OP tree
        child_under_first_parent_only: Tree format only. When True (default), an
            OP with several parents in scope is attached only to its first
            parent. When False, it is attached under every parent (true n-n).

    Returns:
        UserRolesFlatResponse (flat) or UserRolesResponse (tree)
    """
    user_roles = await _load_user_roles(db, user_id, parents_only)

    if response_format == "tree":
        # Pre-fetch parent-child edges in one query so the tree builder never
        # lazy-loads OrganismePublic.parents (avoids MissingGreenlet at scale).
        op_ids = [r.op_id for r in user_roles if r.op_id is not None]
        parent_edges = await _load_parent_child_edges(db, op_ids)
        organismes = build_op_tree_from_roles(
            user_roles,
            parent_edges=parent_edges,
            child_under_first_parent_only=child_under_first_parent_only,
        )
        return UserRolesResponse(user_id=user_id, organismes=organismes)

    # Flat format
    roles = [UserRoleBase.model_validate(r) for r in user_roles]
    return UserRolesFlatResponse(user_id=user_id, roles=roles)


# ---------------------------------------------------------------------------
# Declarative Role Sync — Pure Functions
# ---------------------------------------------------------------------------

# Key type: op_id (str) for OP-scoped roles, None for global roles
RoleKey = str | None


@dataclass
class DesiredRole:
    """A single role entry in the desired state."""

    op_id: str | None
    role: RoleEnum
    is_inherited: bool


@dataclass
class RoleDiff:
    """Result of comparing desired vs current role state."""

    to_insert: list[DesiredRole] = dataclass_field(default_factory=list)
    to_update: list[tuple[UUID, RoleEnum, bool]] = dataclass_field(
        default_factory=list
    )  # (existing_role_id, new_role, new_is_inherited)
    to_delete: list[UUID] = dataclass_field(default_factory=list)  # role_ids to remove


def build_desired_state(
    items: list[RoleAssignmentRequest],
    descendant_map: dict[str, list[str]],
) -> dict[RoleKey, DesiredRole]:
    """Compute full desired role set from explicit items + cascade inheritance.

    Algorithm:
    1. Collect all explicit OP IDs from the payload
    2. For each item with cascade_to_descendants=True, compute claimed descendants
       MINUS any OP that is also explicit in the payload (explicit cuts chain)
    3. Build desired state: explicit roles (is_inherited=False) + inherited roles (True)

    Args:
        items: List of RoleAssignmentRequest from the request payload
        descendant_map: Pre-fetched {op_id: [descendant_ids]} for cascade=True items

    Returns:
        Dict keyed by op_id (or None for global) → DesiredRole
    """
    desired: dict[RoleKey, DesiredRole] = {}

    # All explicit OP IDs in the payload (used to cut cascade chains)
    explicit_op_ids: set[str] = {item.op_id for item in items if item.op_id is not None}

    # Step 1: Add all explicit roles
    for item in items:
        key: RoleKey = item.op_id
        desired[key] = DesiredRole(op_id=item.op_id, role=item.role, is_inherited=False)

    # Step 2: Add inherited roles from cascade
    for item in items:
        if not item.cascade_to_descendants or item.op_id is None:
            continue

        descendants = descendant_map.get(item.op_id, [])
        for desc_id in descendants:
            # Explicit cuts chain: if descendant is explicitly in payload, skip
            if desc_id in explicit_op_ids:
                continue
            # If already claimed by a cascade, the last writer wins.
            # Since we iterate items in order, later cascades override earlier ones.
            # But the "closer explicit wins" rule is already handled by explicit_op_ids check.
            desired[desc_id] = DesiredRole(
                op_id=desc_id, role=item.role, is_inherited=True
            )

    return desired


def diff_roles(
    desired: dict[RoleKey, DesiredRole],
    current_roles: list[UserRole],
    deletable_op_ids: set[str] | None = None,
) -> RoleDiff:
    """Compare desired state vs current DB state to produce a diff.

    Comparison key: op_id (None for global).
    - In desired but not current → INSERT
    - Same key, different role or is_inherited → UPDATE
    - In current but not desired → DELETE
    - Identical → no-op

    Args:
        desired: Output of build_desired_state()
        current_roles: List of UserRole ORM objects from DB
        deletable_op_ids: When provided, only roles scoped to those OP ids may
            be deleted: current roles outside that perimeter (other OPs, global
            roles whose key is None) are preserved. ``None`` means unrestricted
            (global admin callers).

    Returns:
        RoleDiff with to_insert, to_update, to_delete
    """
    diff = RoleDiff()

    # Index current roles by op_id key
    current_by_key: dict[RoleKey, UserRole] = {}
    for role_obj in current_roles:
        current_by_key[role_obj.op_id] = role_obj

    # Check desired vs current
    for key, desired_role in desired.items():
        if key in current_by_key:
            existing = current_by_key[key]
            existing_role = RoleEnum(existing.role)
            if (
                existing_role != desired_role.role
                or existing.is_inherited != desired_role.is_inherited
            ):
                diff.to_update.append(
                    (existing.id, desired_role.role, desired_role.is_inherited)
                )
        else:
            diff.to_insert.append(desired_role)

    # Check current vs desired (deletions)
    for key, existing in current_by_key.items():
        if key in desired:
            continue
        # Scoped caller: a role outside its perimeter is out of the declarative
        # sync's reach (global roles have key None and are never in the set).
        if deletable_op_ids is not None and key not in deletable_op_ids:
            continue
        diff.to_delete.append(existing.id)

    return diff


# ---------------------------------------------------------------------------
# Declarative Role Sync — DB Operations
# ---------------------------------------------------------------------------


async def _execute_role_diff(
    db: AsyncSession, user_id: UUID, role_diff: RoleDiff
) -> None:
    """Execute the computed diff against the database.

    Performs bulk INSERT, UPDATE, DELETE in a single flush (no commit).
    """
    # Deletes
    if role_diff.to_delete:
        stmt = delete(UserRole).where(UserRole.id.in_(role_diff.to_delete))
        await db.execute(stmt)

    # Updates
    for role_id, new_role, new_is_inherited in role_diff.to_update:
        stmt = (
            update(UserRole)
            .where(UserRole.id == role_id)
            .values(role=new_role.value, is_inherited=new_is_inherited)
        )
        await db.execute(stmt)

    # Inserts
    for desired_role in role_diff.to_insert:
        db.add(
            UserRole(
                user_id=user_id,
                op_id=desired_role.op_id,
                role=desired_role.role.value,
                is_inherited=desired_role.is_inherited,
            )
        )

    await db.flush()


def _snapshot_role_values(current_roles: list[UserRole]) -> dict[UUID, dict]:
    """Audited values of the current rows, keyed by row id, frozen BEFORE the
    diff is executed: the bulk ORM UPDATEs of ``_execute_role_diff`` are
    synchronised onto the loaded instances, so reading them afterwards would
    return the new values as the old ones."""
    return {
        cast(UUID, role.id): _role_values(role.role, role.op_id, role.is_inherited)
        for role in current_roles
    }


async def _log_role_diff(
    db: AsyncSession,
    user: User,
    roles_before: dict[UUID, dict],
    role_diff: RoleDiff,
) -> None:
    """Audit the direct roles touched by a declarative sync.

    ``roles_before`` is the snapshot of ``_snapshot_role_values`` taken before
    the diff was executed. One event per applied difference; the inherited
    rows recomputed by the cascade are its effect and are not audited, and an
    unchanged payload writes nothing.
    """
    for desired in role_diff.to_insert:
        if not desired.is_inherited:
            await _log_role_change(
                db,
                user,
                desired.op_id,
                None,
                _role_values(desired.role, desired.op_id, False),
            )
    for role_id, new_role, new_is_inherited in role_diff.to_update:
        old = roles_before[role_id]
        if old["is_inherited"] and new_is_inherited:
            continue
        await _log_role_change(
            db,
            user,
            old["op_id"],
            old,
            _role_values(new_role, old["op_id"], new_is_inherited),
        )
    for role_id in role_diff.to_delete:
        old = roles_before[role_id]
        if old["is_inherited"]:
            continue
        await _log_role_change(db, user, old["op_id"], old, None)


# ---------------------------------------------------------------------------
# Hierarchy change resync (IS-1923, reused by IS-1625)
# ---------------------------------------------------------------------------


@dataclass
class ResyncResult:
    """Counts of what a hierarchy change resync touched."""

    users_touched: int = 0
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    favorites_deleted: int = 0


def infer_cascade(child_ids: Sequence[str], inherited_op_ids: set[str]) -> bool:
    """Guess whether a direct role propagates to the descendants of its OP.

    The cascade flag chosen at grant time is not stored on ``user_op_role``,
    so it is read back from its effect: a direct role cascades when the user
    holds an inherited row on at least one direct child of the OP. An OP
    without children gives no evidence: the product default (cascade) applies.

    Args:
        child_ids: Direct children of the OP (before the hierarchy change)
        inherited_op_ids: OPs on which the user holds an inherited row

    Returns:
        True when the direct role is considered cascading
    """
    if not child_ids:
        return True
    return any(child_id in inherited_op_ids for child_id in child_ids)


def build_inferred_role_choices(
    direct_rows: Sequence[UserRole],
    inherited_op_ids: set[str],
    children_by_op: dict[str, list[str]],
    ancestor_closure: dict[str, set[str]],
    cascading_op_ids: frozenset[str] = frozenset(),
) -> list[RoleAssignmentRequest]:
    """Rebuild the explicit role choices of a user from their direct rows.

    Global rows (``op_id`` None) never cascade and are skipped. The cascade
    flag of each OP-scoped direct row is inferred with :func:`infer_cascade`,
    unless its OP is in ``cascading_op_ids``: a direct row there always cascades.
    Items are ordered so that an item whose OP lies below another item's OP
    comes after it: :func:`build_desired_state` is last-writer-wins, so the
    closest explicit ancestor decides the inherited role of a descendant.

    Args:
        direct_rows: The user's rows with ``is_inherited`` False
        inherited_op_ids: OPs on which the user holds an inherited row
        children_by_op: Direct children of every OP of ``direct_rows``
        ancestor_closure: ``{ancestor: ids below it}`` covering those OPs
        cascading_op_ids: OPs whose direct rows cascade without inference

    Returns:
        RoleAssignmentRequest list ready for :func:`build_desired_state`
    """
    op_rows = [row for row in direct_rows if row.op_id is not None]
    item_ops = {row.op_id for row in op_rows}

    def depth(op_id: str) -> int:
        # Number of other items that are ancestors of this one.
        return sum(
            1
            for other in item_ops
            if other != op_id and op_id in ancestor_closure.get(other, set())
        )

    choices: list[RoleAssignmentRequest] = []
    for row in sorted(op_rows, key=lambda r: (depth(r.op_id), r.op_id)):
        choices.append(
            RoleAssignmentRequest(
                op_id=row.op_id,
                role=RoleEnum(row.role),
                cascade_to_descendants=row.op_id in cascading_op_ids
                or infer_cascade(children_by_op.get(row.op_id, []), inherited_op_ids),
            )
        )
    return choices


async def _load_direct_children_by_op(
    db: AsyncSession, op_ids: Iterable[str]
) -> dict[str, list[str]]:
    """Load ``{parent_id: [child ids]}`` for ``op_ids`` in one query."""
    op_ids = list(op_ids)
    children_by_op: dict[str, list[str]] = {}
    if not op_ids:
        return children_by_op
    rows = await db.execute(
        select(OrganismePublicParent.parent_id, OrganismePublicParent.child_id).where(
            OrganismePublicParent.parent_id.in_(op_ids)
        )
    )
    for parent_id, child_id in rows.all():
        children_by_op.setdefault(parent_id, []).append(child_id)
    return children_by_op


async def resync_inherited_roles_after_children_change(
    db: AsyncSession,
    op_id: str,
    former_child_ids: Sequence[str],
    cascade_direct_roles: bool = False,
) -> ResyncResult:
    """Recompute inherited roles and favorites after the children of an OP changed.

    Inherited roles are materialized rows, so replacing the children of
    ``op_id`` (see ``replace_op_children``) leaves them stale: users keep
    access to the children that left the perimeter and get nothing on the
    children that joined it. This recomputes, for every user holding a row on
    ``op_id`` or in the old/new subtree, the inherited rows of the affected
    subtree from their direct roles, then removes the favorites that became
    inaccessible. Explicit (direct) rows are never touched, and nothing outside
    the affected subtree is ever written. Nothing is committed: the caller
    owns the transaction so the resync lands with the hierarchy change.

    The cascade flag of direct roles is inferred (see :func:`infer_cascade`).
    Known limits: a direct role on ``op_id`` granted without cascade whose
    children carry inherited rows from another parent is treated as cascading;
    two unrelated cascading parents of the same OP with different roles are
    resolved by op id order.

    With ``cascade_direct_roles`` (a perimeter declaration), every direct role
    on ``op_id`` cascades without inference and the resync runs even when the
    children did not change: users granted before the perimeter was confirmed
    (first connection, demande d'accès) hold no inherited row to infer from,
    and the declaration is what opens the member collectivities to them.

    Args:
        db: Database session (flushed, not committed)
        op_id: SIREN of the OP whose direct children were replaced
        former_child_ids: Direct children of ``op_id`` before the replacement
        cascade_direct_roles: Treat every direct role on ``op_id`` as cascading

    Returns:
        ResyncResult with the counts of rows touched
    """
    result = ResyncResult()
    former = {child for child in former_child_ids if child}
    current_children = await _load_direct_children_by_op(db, [op_id])
    new = set(current_children.get(op_id, []))
    removed = former - new
    added = new - former
    if not removed and not added and not cascade_direct_roles:
        return result

    # Old and new subtree of op_id (op_id itself excluded): the only OPs on
    # which inherited rows may have become stale or missing.
    affected = await get_descendant_ids_of_many(db, {op_id} | removed)
    affected |= removed
    affected.discard(op_id)
    if not affected:
        return result

    # Every user holding any row on op_id or in the affected subtree. Users
    # cascading from an ancestor of op_id are found through their inherited
    # row on op_id.
    rows = await db.execute(
        select(UserRole).where(UserRole.op_id.in_(affected | {op_id}))
    )
    candidate_ids = {row.user_id for row in rows.scalars().all()}
    if not candidate_ids:
        return result

    rows = await db.execute(
        select(UserRole)
        .where(UserRole.user_id.in_(candidate_ids))
        .execution_options(populate_existing=True)
    )
    rows_by_user: dict[UUID, list[UserRole]] = {}
    for row in rows.scalars().all():
        rows_by_user.setdefault(row.user_id, []).append(row)

    item_ops = {
        row.op_id
        for user_rows in rows_by_user.values()
        for row in user_rows
        if not row.is_inherited and row.op_id is not None
    }
    # Children of the items' OPs: still the pre-change ones for every OP but
    # op_id, whose former children are restored for the cascade inference.
    children_by_op = await _load_direct_children_by_op(db, item_ops - {op_id})
    children_by_op[op_id] = sorted(former)
    closure = await get_ancestor_closure(db, affected | item_ops)

    cascading_op_ids = frozenset({op_id}) if cascade_direct_roles else frozenset()

    lost_roles: list[tuple[UUID, str]] = []
    for user_id, user_rows in rows_by_user.items():
        direct_rows = [row for row in user_rows if not row.is_inherited]
        inherited_op_ids = {
            row.op_id for row in user_rows if row.is_inherited and row.op_id
        }
        items = build_inferred_role_choices(
            direct_rows,
            inherited_op_ids,
            children_by_op,
            closure,
            cascading_op_ids=cascading_op_ids,
        )
        descendant_map = {
            item.op_id: sorted(closure.get(item.op_id, set()) & affected)
            for item in items
            if item.cascade_to_descendants and item.op_id is not None
        }
        desired = build_desired_state(items, descendant_map)
        desired_affected = {k: v for k, v in desired.items() if k in affected}
        current_affected = [row for row in user_rows if row.op_id in affected]
        role_diff = diff_roles(
            desired_affected, current_affected, deletable_op_ids=affected
        )
        if not (role_diff.to_insert or role_diff.to_update or role_diff.to_delete):
            continue
        await _execute_role_diff(db, user_id, role_diff)
        result.users_touched += 1
        result.inserted += len(role_diff.to_insert)
        result.updated += len(role_diff.to_update)
        result.deleted += len(role_diff.to_delete)
        deleted_ids = set(role_diff.to_delete)
        lost_roles.extend(
            (user_id, row.op_id)
            for row in user_rows
            if row.id in deleted_ids and row.op_id is not None
        )

    # A favorite follows the role row it came with, global role or not.
    result.favorites_deleted = await delete_favorites_on_lost_roles(db, lost_roles)

    logger.info(
        "Resynced inherited roles after children change of OP %s "
        "(%d removed, %d added): %d users touched, +%d/~%d/-%d roles, "
        "%d favorites removed",
        op_id,
        len(removed),
        len(added),
        result.users_touched,
        result.inserted,
        result.updated,
        result.deleted,
        result.favorites_deleted,
    )
    return result


async def sync_user_roles(
    db: AsyncSession,
    user_id: UUID,
    items: list[RoleAssignmentRequest],
    deletable_op_ids: set[str] | None = None,
) -> dict:
    """Declarative role sync orchestrator.

    Validates inputs, computes desired state with cascade, diffs against DB,
    applies changes atomically, and returns counts + updated roles dict.

    Args:
        db: AsyncSession
        user_id: Target user UUID
        items: List of RoleAssignmentRequest from the request payload
        deletable_op_ids: Authorization perimeter of the caller (see
            ``diff_roles``). ``None`` = unrestricted (global admin): every role
            missing from the payload is removed. When set, roles outside the
            perimeter (other OPs, global roles) are preserved.

    Returns:
        Dict with inserted, updated, deleted, total counts + roles dict
    """
    # Local import to avoid circular dependency: user_role → user → user_role
    from app.services.user import build_roles_dict

    # 1. Validate user exists (raises 404)
    user = await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)

    # 2. Validate all OPs exist (role/OP coherence already validated by Pydantic)
    for item in items:
        if item.op_id is not None:
            await get_op_by_siren_or_raise404(db=db, siren=item.op_id)

    # 3. Build descendant map (only for cascade=True items with an op_id)
    descendant_map: dict[str, list[str]] = {}
    for item in items:
        if item.cascade_to_descendants and item.op_id is not None:
            descendant_map[item.op_id] = await get_all_descendant_op_ids(db, item.op_id)

    # 4. Compute desired state
    desired = build_desired_state(items, descendant_map)

    # 5. Load current roles from DB
    current_roles = await _load_user_roles(db, user_id, parents_only=False)

    # 6. Compute diff (roles outside the caller's perimeter are preserved)
    role_diff = diff_roles(desired, current_roles, deletable_op_ids)

    # 7. Execute diff (the audit snapshot is taken first: the bulk UPDATEs
    # are synchronised onto the instances of current_roles)
    roles_before = _snapshot_role_values(current_roles)
    await _execute_role_diff(db, user_id, role_diff)

    # 8. Compute counts before commit (desired state = final truth)
    inserted = len(role_diff.to_insert)
    updated = len(role_diff.to_update)
    deleted = len(role_diff.to_delete)
    total = len(desired)
    counts = {
        "inserted": inserted,
        "updated": updated,
        "deleted": deleted,
        "unchanged": total - inserted - updated,
        "total": total,
    }

    await db.commit()

    # Clean up favorites for OPs the user no longer has access to
    await delete_favorites_for_unauthorized_ops(db, user_id)
    await _log_role_diff(db, user, roles_before, role_diff)

    # 9. Reload for response (populate_existing=True in the function
    # ensures fresh data after bulk Core SQL in _execute_role_diff)
    user = await load_user_with_roles_and_opdetail(db, user_id)
    roles_dict = build_roles_dict(list(user.roles))

    return {
        "user_id": user_id,
        **counts,
        "roles": roles_dict,
    }
