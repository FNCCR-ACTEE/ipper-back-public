"""Permission engine — Casbin-inspired role-based permission checks.

Pure permission logic with no service/DB dependencies.
Used by authorization.py (dependencies), demande_acces.py, and route handlers.

Separated from authorization.py to avoid circular imports.
"""

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import GLOBAL_ROLES, PERMISSIONS_BY_ROLE, RoleEnum
from app.schemas.partner import PartnerResponse
from app.schemas.user import UserResponse


def get_applicable_roles(user: UserResponse, op_id: str | None) -> list[RoleEnum]:
    """Get all roles applicable to this OP context.

    Returns OP-specific roles (exact match on op_id) plus any global roles
    the user holds (which match all OPs).

    user.roles is a dict keyed by opId or "global".
    """
    roles = []
    for key, user_role in user.roles.items():
        if key == op_id:
            roles.append(user_role.role)
        elif key == "global":
            roles.append(user_role.role)
    return roles


def is_allowed(
    user: UserResponse,
    op_id: str | None,
    permission: PermissionEnum,
    module: ModuleEnum,
) -> bool:
    """Single permission check. Casbin-style: check(user, domain, action, resource)."""
    roles = get_applicable_roles(user, op_id)
    return any(
        permission in PERMISSIONS_BY_ROLE.get(role, {}).get(module, set())
        for role in roles
    )


def is_op_admin(user: UserResponse, op_id: str) -> bool:
    """Single definition of "the user administers this OP" for the UI.

    True when the user can grant the data-collection consents of the OP
    (write on ``gestion_mandats``): direct or inherited OP admin, or a global
    IPPER role. Shown flags (banner, declaration screens) must use this check
    so they never contradict what the user is actually allowed to do.
    """
    return is_allowed(user, op_id, PermissionEnum.write, ModuleEnum.gestion_mandats)


def has_global_ipper_access(user: UserResponse) -> bool:
    """Check if user has a global IPPER role (ipper_editor or ipper_admin)."""
    return is_allowed(user, None, PermissionEnum.read, ModuleEnum.administration)


def get_allowed_op_ids(
    user: UserResponse,
    permission: PermissionEnum,
    module: ModuleEnum,
) -> set[str]:
    """OP ids where the user holds ``permission`` on ``module``.

    The OP-scoped counterpart of :func:`has_global_ipper_access`: only the OPs
    the user is explicitly attached to (``user.roles`` keys, inherited roles
    included) are returned, so it is a *perimeter* check. Global roles are left
    out on purpose — they match every OP, which is what
    :func:`has_global_ipper_access` answers.

    Used to bound write operations issued from a payload: a Tier-2 (OP admin)
    caller may only act on the resulting OP set.
    """
    return {
        op_id
        for op_id, user_role in user.roles.items()
        if user_role.role not in GLOBAL_ROLES
        and permission in PERMISSIONS_BY_ROLE.get(user_role.role, {}).get(module, set())
    }


def get_applicable_scopes(partner: PartnerResponse, op_id: str | None) -> set[str]:
    """Get all scopes applicable to this OP context — mirror of get_applicable_roles.

    Returns the OP-specific scopes (exact match on op_id) plus any global scopes
    the key holds (which match all OPs).

    partner.scopes is a dict keyed by opId or "global", each value a list of
    "module:permission" scope strings.
    """
    scopes: set[str] = set()
    for key, scope_list in partner.scopes.items():
        if key == op_id or key == "global":
            scopes.update(scope_list)
    return scopes


def is_allowed_api(
    partner: PartnerResponse,
    op_id: str | None,
    permission: PermissionEnum,
    module: ModuleEnum,
) -> bool:
    """Single scope check — the API-key analogue of :func:`is_allowed`.

    Scope-based (the key's scopes) rather than role-based (the user's roles),
    but same shape: check(partner, domain, action, resource).
    """
    return f"{module.value}:{permission.value}" in get_applicable_scopes(partner, op_id)
