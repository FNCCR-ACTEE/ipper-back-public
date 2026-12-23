"""Unit tests for the OP perimeter helper of the permission engine.

``get_allowed_op_ids`` bounds payload-driven write operations (e.g. the
declarative role sync) to the OPs a non-global caller actually administers.
"""

from uuid import uuid4

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import RoleEnum
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.permission import get_allowed_op_ids, has_global_ipper_access


OP_A = "111111111"
OP_B = "222222222"


def _make_user(roles: dict[str, RoleEnum]) -> UserResponse:
    """Build a UserResponse carrying the given roles (key = opId or 'global')."""
    return UserResponse(
        id=uuid4(),
        email="user@example.com",
        prenom="Test",
        nom="User",
        is_active=True,
        is_pending=False,
        roles={key: UserRoleDetailResponse(role=role) for key, role in roles.items()},
    )


def _manageable_op_ids(user: UserResponse) -> set[str]:
    return get_allowed_op_ids(user, PermissionEnum.delete, ModuleEnum.gestion_equipe)


class TestGetAllowedOpIds:
    def test_op_admin_perimeter_is_its_administered_ops(self):
        """GIVEN an OP admin on two OPs with an inherited role on a third
        WHEN the manageable OP ids are computed
        THEN every OP of its roles dict is returned
        """
        user = _make_user({OP_A: RoleEnum.admin, OP_B: RoleEnum.admin})

        assert _manageable_op_ids(user) == {OP_A, OP_B}

    def test_reader_and_editor_have_no_perimeter(self):
        """GIVEN OP-scoped roles without gestion_equipe delete permission
        WHEN the manageable OP ids are computed
        THEN the perimeter is empty
        """
        user = _make_user({OP_A: RoleEnum.reader, OP_B: RoleEnum.editor})

        assert _manageable_op_ids(user) == set()

    def test_global_roles_are_excluded_from_the_perimeter(self):
        """GIVEN a global ipper_admin role (which matches every OP)
        WHEN the manageable OP ids are computed
        THEN the perimeter is empty — global callers are unrestricted, not scoped
        """
        user = _make_user({"global": RoleEnum.ipper_admin})

        assert _manageable_op_ids(user) == set()
        assert has_global_ipper_access(user) is True

    def test_perimeter_ignores_roles_of_other_modules(self):
        """GIVEN an editor allowed to delete sites but not team roles
        WHEN the manageable OP ids are computed for gestion_equipe
        THEN the OP is not part of the role-management perimeter
        """
        user = _make_user({OP_A: RoleEnum.editor})

        assert get_allowed_op_ids(
            user, PermissionEnum.delete, ModuleEnum.sites_batiments
        ) == {OP_A}
        assert _manageable_op_ids(user) == set()
