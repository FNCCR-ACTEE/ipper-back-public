"""Management-side authorization for API keys.

Expresses "who may manage keys" using the **existing**, untouched permission
engine (``app/services/permission.py::is_allowed``) on the ``gestion_equipe``
module — the OP-administration right, granted to OP ``admin`` and to the global
``ipper_editor`` / ``ipper_admin`` roles. Reusing ``gestion_equipe`` (rather than
a dedicated ``gestion_cles_api`` module) keeps the front-end permissions matrix
unchanged: no new module surfaces in ``/user-permissions/matrix``. API-key
management is thus a pure complement: it adds rules, it does not modify the
engine.

Two families of keys, two sets of rules:

- **Internal keys** (``owner_op_id`` NULL — Lauréat, partner reporting, site
  import…) belong to the IPPER team: only a super admin (global
  ``gestion_equipe.write``) may see, create, edit, renew or revoke them. An OP
  admin never sees an internal key, even one covering their OP — otherwise the
  admin of any commune covered by the Lauréat key could revoke it for everyone.
- **Collectivité keys** (``owner_op_id`` set) belong to the owner OP's admins:
  they mint, list and revoke them with their ``gestion_equipe`` rights on that
  OP, and may only delegate data they can read themselves. A super admin may
  mint, see and revoke such a key, but never edits it.
"""

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.authorization import InsufficientPermissionsError
from app.models.partner import Partner
from app.schemas.user import UserResponse
from app.services.permission import is_allowed


def is_super_admin(user: UserResponse) -> bool:
    """True iff the user holds a *global* ``gestion_equipe.write`` permission.

    With the current role matrix, the global roles ``ipper_editor`` and
    ``ipper_admin`` qualify.
    """
    return is_allowed(user, None, PermissionEnum.write, ModuleEnum.gestion_equipe)


def assert_super_admin(user: UserResponse) -> None:
    """Gate for everything that touches internal keys (and the OP search)."""
    if not is_super_admin(user):
        raise InsufficientPermissionsError()


def manageable_owner_op_ids(user: UserResponse) -> list[str] | None:
    """Resolve the ownership filter of a key listing.

    Returns:
        - ``None`` for a super admin → no restriction (every family, every OP).
        - otherwise the OPs on which the user holds ``gestion_equipe.read`` →
          the caller must restrict the listing to *collectivité* keys owned by
          those OPs.

    Raises:
        InsufficientPermissionsError: if the user administers no OP at all.
    """
    if is_super_admin(user):
        return None
    op_ids = [
        op_id
        for op_id in user.roles
        if op_id != "global"
        and is_allowed(user, op_id, PermissionEnum.read, ModuleEnum.gestion_equipe)
    ]
    if not op_ids:
        raise InsufficientPermissionsError()
    return op_ids


def assert_can_manage_key(
    user: UserResponse, partner: Partner, permission: PermissionEnum
) -> None:
    """Authorize detail (read) / edit (write) / revoke (delete) on a key.

    - internal key → super admin only, whatever the permission.
    - collectivité key → never edited (a new key is minted instead, by its
      owner OP's admins); read and revoke go to a super admin or to the
      permission on ``gestion_equipe`` of the owner OP.
    """
    if partner.owner_op_id is None:
        assert_super_admin(user)
        return
    if permission is PermissionEnum.write:
        raise InsufficientPermissionsError()
    if is_super_admin(user):
        return
    if not is_allowed(user, partner.owner_op_id, permission, ModuleEnum.gestion_equipe):
        raise InsufficientPermissionsError()


def assert_can_create_key(
    user: UserResponse, owner_op_id: str | None, scopes: list[str]
) -> None:
    """Authorize a creation (a renewal is one).

    - internal key (no owner OP) → super admin only.
    - collectivité key → ``gestion_equipe.write`` on the owner OP, and the
      right to *read* every data the key will expose: an admin cannot delegate
      a read they do not hold themselves.
    """
    if owner_op_id is None:
        assert_super_admin(user)
        return
    if not is_allowed(
        user, owner_op_id, PermissionEnum.write, ModuleEnum.gestion_equipe
    ):
        raise InsufficientPermissionsError()
    for scope in scopes:
        module = ModuleEnum(scope.split(":", 1)[0])
        if not is_allowed(user, owner_op_id, PermissionEnum.read, module):
            raise InsufficientPermissionsError()


def assert_can_list_keys_of_op(user: UserResponse, op_id: str) -> None:
    """Gate of the ``ownerOpId`` listing filter: super admin, or ``gestion_equipe``
    read on that OP."""
    if is_super_admin(user):
        return
    if not is_allowed(user, op_id, PermissionEnum.read, ModuleEnum.gestion_equipe):
        raise InsufficientPermissionsError()
