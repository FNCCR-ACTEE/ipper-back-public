"""Unit tests for the management-side authorization of API keys."""

import pytest

from app.enums.role import RoleEnum
from app.exceptions.authorization import InsufficientPermissionsError
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.partner_permission import (
    assert_can_create_key,
    assert_can_list_keys_of_op,
)


OP = "219400801"
OTHER_OP = "219200466"


def _user(roles: dict[str, RoleEnum]) -> UserResponse:
    return UserResponse(
        id="bbc9f832-851c-41ab-8644-6167c2b64b02",
        email="x@example.org",
        is_active=True,
        is_pending=False,
        roles={
            key: UserRoleDetailResponse(role=role, is_inherited=False, op_detail=None)
            for key, role in roles.items()
        },
    )


class TestAssertCanCreateKey:
    def test_internal_key_needs_a_super_admin(self):
        """GIVEN an OP admin and a global ipper_admin
        WHEN each asks to mint an internal key
        THEN only the super admin passes
        """
        assert_can_create_key(_user({"global": RoleEnum.ipper_admin}), None, [])
        with pytest.raises(InsufficientPermissionsError):
            assert_can_create_key(_user({OP: RoleEnum.admin}), None, [])

    def test_collectivite_key_needs_gestion_equipe_write_on_the_owner_op(self):
        """GIVEN an admin of OP and a reader of OP
        WHEN each asks to mint a key owned by OP, and the admin one owned by
             another OP
        THEN the admin passes on their OP only, the reader never
        """
        admin = _user({OP: RoleEnum.admin})
        assert_can_create_key(admin, OP, ["sites_batiments:read"])
        with pytest.raises(InsufficientPermissionsError):
            assert_can_create_key(admin, OTHER_OP, ["sites_batiments:read"])
        with pytest.raises(InsufficientPermissionsError):
            assert_can_create_key(
                _user({OP: RoleEnum.reader}), OP, ["sites_batiments:read"]
            )

    def test_super_admin_may_mint_a_collectivite_key_anywhere(self):
        assert_can_create_key(
            _user({"global": RoleEnum.ipper_editor}), OP, ["energies_pdl:read"]
        )


class TestAssertCanListKeysOfOp:
    def test_super_admin_or_reader_of_gestion_equipe_on_that_op(self):
        """GIVEN a super admin, an admin of OP and an admin of another OP
        WHEN each asks to list the keys of OP
        THEN the first two pass and the third is refused
        """
        assert_can_list_keys_of_op(_user({"global": RoleEnum.ipper_admin}), OP)
        assert_can_list_keys_of_op(_user({OP: RoleEnum.admin}), OP)
        with pytest.raises(InsufficientPermissionsError):
            assert_can_list_keys_of_op(_user({OTHER_OP: RoleEnum.admin}), OP)
