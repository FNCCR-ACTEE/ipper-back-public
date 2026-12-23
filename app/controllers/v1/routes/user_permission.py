"""User permissions endpoints.

Exposes the static permissions matrix and the user's own permissions.
"""

from fastapi import APIRouter, Query
from pydantic.alias_generators import to_camel

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import PERMISSIONS_BY_ROLE
from app.schemas.user import UserResponse
from app.schemas.user_role import PermissionsMatrixResponse
from app.services.authorization import authorize_authenticated


router = APIRouter(prefix="/user-permissions")


def _build_permissions_matrix() -> PermissionsMatrixResponse:
    """Build the static permissions matrix response from PERMISSIONS_BY_ROLE."""
    roles_dict: dict[str, dict[str, list[str]]] = {}
    for role, modules in PERMISSIONS_BY_ROLE.items():
        module_perms: dict[str, list[str]] = {}
        for module, perms in modules.items():
            module_perms[to_camel(module.value)] = sorted(p.value for p in perms)
        roles_dict[role.value] = module_perms

    return PermissionsMatrixResponse(
        roles=roles_dict,
        modules=[to_camel(m.value) for m in ModuleEnum],
        permissions=[p.value for p in PermissionEnum],
    )


# Pre-computed at module load time (static data, never changes)
_PERMISSIONS_MATRIX = _build_permissions_matrix()


@router.get(
    "/matrix",
    response_model=PermissionsMatrixResponse,
    summary="Get the static role/permission matrix",
    description="Returns the complete permissions matrix mapping every role "
    "to its allowed permissions per module. Static reference data.",
    responses={
        200: {"description": "Permissions matrix returned successfully"},
    },
)
async def list_matrice_permissions(
    _auth: UserResponse = authorize_authenticated(),
) -> PermissionsMatrixResponse:
    """Return the static role-to-module-to-permissions matrix."""
    return _PERMISSIONS_MATRIX


@router.get(
    "/mine",
    response_model=dict,
    summary="Get my permissions",
    description="Returns the permissions of the currently authenticated user, "
    "grouped by OP then by module. Global permissions are always included "
    "under the 'global' key. Optionally filter by opIds.",
    responses={
        200: {"description": "User permissions returned successfully"},
    },
)
async def list_my_permissions(
    current_user: UserResponse = authorize_authenticated(),
    op_ids: list[str] | None = Query(
        default=None, alias="opIds", description="Filter by OP SIRENs (comma-separated)"
    ),
) -> dict:
    """Return the current user's permissions grouped by OP."""
    permissions: dict[str, dict] = {}

    for role_key, user_role in current_user.roles.items():
        role_perms = PERMISSIONS_BY_ROLE.get(user_role.role, {})
        is_global = role_key == "global"

        # Skip if filtering by opIds and this OP is not in the list
        if not is_global and op_ids and role_key not in op_ids:
            continue

        if role_key not in permissions:
            # Initialize with empty permissions for all modules
            permissions[role_key] = {
                "isInherited": user_role.is_inherited,
            }
            for module in ModuleEnum:
                permissions[role_key][to_camel(module.value)] = []

        # Merge permissions for each module
        for module, perms in role_perms.items():
            module_key = to_camel(module.value)
            existing = set(permissions[role_key][module_key])
            existing.update(p.value for p in perms)
            permissions[role_key][module_key] = sorted(existing)

    return {
        "userId": str(current_user.id),
        "permissions": permissions,
    }
