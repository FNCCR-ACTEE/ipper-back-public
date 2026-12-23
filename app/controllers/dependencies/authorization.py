"""
Dépendances FastAPI pour la gestion des autorisations.

Ce module regroupe les vérifications d'accès basées sur les rôles (admin, super admin, etc.).
Chaque fonction retourne l'utilisateur courant si les conditions de rôle sont remplies,
sinon une exception HTTP 403 est levée.
"""

import logging

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.core.settings import get_cryptography_settings
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import GLOBAL_ROLES
from app.exceptions.authorization import InsufficientPermissionsError
from app.schemas.user import UserResponse
from app.schemas.user_role import RoleAssignmentRequest
from app.services.authentication import get_current_user_from_token
from app.services.permission import (
    get_allowed_op_ids,
    has_global_ipper_access,
)
from app.utils.jwt import get_access_token


logger = logging.getLogger(__name__)


async def current_user_dependency(
    token: str = Depends(get_access_token),
    crypto=Depends(get_cryptography_settings),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    return await get_current_user_from_token(token, crypto, db)


async def validate_batch_authorization(
    current_user: UserResponse, role_choices: list[RoleAssignmentRequest]
) -> set[str] | None:
    """Validate two-tier authorization for batch operations.

    Tier 1: IPPER admin/editor → Full control (any OP)
    Tier 2: Per-OP → delete permission on gestion_equipe required

    Args:
        current_user: Current authenticated user
        role_choices: List of role choices to validate

    Returns:
        ``None`` when the caller is a global IPPER admin/editor (unrestricted
        scope), otherwise the set of OP ids the caller is allowed to manage
        roles for. Callers must restrict deletions to that set: on the
        declarative sync endpoint, any current role absent from the payload
        would otherwise be deleted (including global roles and roles of OPs the
        caller does not administer).

    Raises:
        InsufficientPermissionsError 403: If a non-global caller sends an empty
            payload — it carries no OP to check and would wipe every role of the
            target user.
        HTTPException 422: If user lacks permission to manage roles for target OPs
    """
    # Tier 1: IPPER admin/editor → OK for everything
    if has_global_ipper_access(current_user):
        logger.info(
            f"IPPER admin/editor {current_user.email} authorized for batch operation"
        )
        return None

    # Tier 2: Per-OP permission check → verify each OP
    logger.info(f"Validating OP permissions for {current_user.email}")

    # Empty payload: no OP to check, and the declarative sync would compute an
    # empty desired state (i.e. delete every role of the target user).
    if not role_choices:
        logger.warning(
            f"Authorization failed: {current_user.email} sent an empty role list"
        )
        raise InsufficientPermissionsError()

    manageable_op_ids = get_allowed_op_ids(
        current_user, PermissionEnum.delete, ModuleEnum.gestion_equipe
    )

    for choice in role_choices:
        # Global roles can only be assigned by ipper_admin/ipper_editor (Tier 1 above)
        if choice.role in GLOBAL_ROLES:
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Seul un administrateur IPPER peut assigner des rôles globaux",
            )

        # User must have delete permission on gestion_equipe for this OP
        if choice.op_id not in manageable_op_ids:
            logger.warning(
                f"Authorization failed: {current_user.email} lacks delete permission "
                f"on gestion_equipe for OP {choice.op_id}"
            )
            raise HTTPException(
                status_code=HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Vous n'avez pas la permission de gérer les rôles "
                f"de l'organisme {choice.op_id}",
            )

    logger.info(f"User {current_user.email} authorized for {len(role_choices)} OPs")
    return manageable_op_ids
