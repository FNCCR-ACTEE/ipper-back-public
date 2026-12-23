"""Unit tests of the audit events written by the role services.

A role event is carried by the user whose rights change and attached to the
OP of the role; the inherited rows recomputed by a cascade are never audited.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import ENTITY_USER_ROLE
from app.enums.role import RoleEnum
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.user_role import UserRoleCreate
from app.services.user_role import (
    DesiredRole,
    RoleDiff,
    _log_role_diff,
    _snapshot_role_values,
    create_user_role,
)


MODULE = "app.services.user_role"
OP_ID = "123456789"
OP_NAME = "Mairie de Test"


def _values(role: str, op_id: str | None, is_inherited: bool) -> dict:
    return {"role": role, "op_id": op_id, "is_inherited": is_inherited}


@pytest.fixture
def user() -> User:
    return User(
        id=uuid4(),
        email="jean.dupont@example.org",
        prenom="Jean",
        nom="Dupont",
        is_active=True,
    )


@pytest.fixture
def db() -> AsyncMock:
    return AsyncMock()


@pytest.mark.asyncio
class TestCreateUserRoleAudit:
    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    @patch(f"{MODULE}.get_user_role_by_user_and_op", return_value=None)
    @patch(f"{MODULE}.get_op_by_siren_or_raise404")
    @patch(f"{MODULE}.get_user_by_id")
    async def test_new_direct_role_is_audited_as_create(
        self,
        mock_get_user,
        _mock_get_op,
        _mock_get_role,
        _mock_op_name,
        mock_log_create,
        mock_log_update,
        db,
        user,
    ):
        """GIVEN a user without any role on the OP
        WHEN an editor role is created for them on that OP
        THEN one CREATE event names the user, is attached to the OP and
        carries the direct role
        """
        mock_get_user.return_value = user

        await create_user_role(
            user.id, UserRoleCreate(op_id=OP_ID, role=RoleEnum.editor), db
        )

        mock_log_create.assert_awaited_once_with(
            entity_type=ENTITY_USER_ROLE,
            entity_id=user.id,
            entity_name="Jean Dupont",
            op_id=OP_ID,
            op_name=OP_NAME,
            new_values=_values("editor", OP_ID, False),
        )
        mock_log_update.assert_not_awaited()

    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_op_name_by_id", return_value=OP_NAME)
    @patch(f"{MODULE}.get_user_role_by_user_and_op")
    @patch(f"{MODULE}.get_op_by_siren_or_raise404")
    @patch(f"{MODULE}.get_user_by_id")
    async def test_promotion_of_an_inherited_role_is_audited_as_update(
        self,
        mock_get_user,
        _mock_get_op,
        mock_get_role,
        _mock_op_name,
        mock_log_create,
        mock_log_update,
        db,
        user,
    ):
        """GIVEN a user holding an inherited reader role on the OP
        WHEN an editor role is explicitly created on that OP
        THEN the row is promoted and one UPDATE event records the inherited
        role before and the direct role after
        """
        mock_get_user.return_value = user
        mock_get_role.return_value = UserRole(
            user_id=user.id, op_id=OP_ID, role=RoleEnum.reader, is_inherited=True
        )

        await create_user_role(
            user.id, UserRoleCreate(op_id=OP_ID, role=RoleEnum.editor), db
        )

        mock_log_update.assert_awaited_once_with(
            entity_type=ENTITY_USER_ROLE,
            entity_id=user.id,
            entity_name="Jean Dupont",
            op_id=OP_ID,
            op_name=OP_NAME,
            old_values=_values("reader", OP_ID, True),
            new_values=_values("editor", OP_ID, False),
        )
        mock_log_create.assert_not_awaited()

    @patch(f"{MODULE}.log_update_audit")
    @patch(f"{MODULE}.log_create_audit")
    @patch(f"{MODULE}.get_user_role_by_user_and_op")
    @patch(f"{MODULE}.get_op_by_siren_or_raise404")
    @patch(f"{MODULE}.get_user_by_id")
    async def test_idempotent_creation_writes_nothing(
        self,
        mock_get_user,
        _mock_get_op,
        mock_get_role,
        mock_log_create,
        mock_log_update,
        db,
        user,
    ):
        """GIVEN a user already holding the same direct role on the OP
        WHEN the same role is created again
        THEN nothing changes and no audit event is written
        """
        mock_get_user.return_value = user
        mock_get_role.return_value = UserRole(
            user_id=user.id, op_id=OP_ID, role=RoleEnum.editor, is_inherited=False
        )

        await create_user_role(
            user.id, UserRoleCreate(op_id=OP_ID, role=RoleEnum.editor), db
        )

        mock_log_create.assert_not_awaited()
        mock_log_update.assert_not_awaited()


@pytest.mark.asyncio
class TestLogRoleDiff:
    @patch(f"{MODULE}._log_role_change")
    async def test_only_direct_rows_are_audited(self, mock_change, db, user):
        """GIVEN a sync diff mixing direct and inherited rows
        WHEN its audit events are written
        THEN one event per direct insert, direct update and direct delete is
        written, and the inherited rows recomputed by the cascade are skipped
        """
        direct = UserRole(id=uuid4(), user_id=user.id, op_id="111111111", role="editor")
        inherited = UserRole(
            id=uuid4(),
            user_id=user.id,
            op_id="222222222",
            role="editor",
            is_inherited=True,
        )
        promoted = UserRole(
            id=uuid4(),
            user_id=user.id,
            op_id="333333333",
            role="reader",
            is_inherited=True,
        )
        inherited_gone = UserRole(
            id=uuid4(),
            user_id=user.id,
            op_id="666666666",
            role="editor",
            is_inherited=True,
        )
        diff = RoleDiff(
            to_insert=[
                DesiredRole("444444444", RoleEnum.admin, False),
                DesiredRole("555555555", RoleEnum.admin, True),
            ],
            to_update=[
                (inherited.id, RoleEnum.admin, True),
                (promoted.id, RoleEnum.admin, False),
            ],
            to_delete=[direct.id, inherited_gone.id],
        )

        await _log_role_diff(
            db,
            user,
            _snapshot_role_values([direct, inherited, promoted, inherited_gone]),
            diff,
        )

        events = [
            (call.args[2], call.args[3], call.args[4])
            for call in mock_change.await_args_list
        ]
        assert events == [
            ("444444444", None, _values("admin", "444444444", False)),
            (
                "333333333",
                _values("reader", "333333333", True),
                _values("admin", "333333333", False),
            ),
            ("111111111", _values("editor", "111111111", False), None),
        ]

    @patch(f"{MODULE}._log_role_change")
    async def test_unchanged_payload_writes_nothing(self, mock_change, db, user):
        """GIVEN a sync whose diff is empty
        WHEN its audit events are written
        THEN no event is written
        """
        await _log_role_diff(db, user, {}, RoleDiff())

        mock_change.assert_not_awaited()

    @patch(f"{MODULE}._log_role_change")
    async def test_old_values_come_from_the_snapshot_not_the_instances(
        self, mock_change, db, user
    ):
        """GIVEN a direct role whose instance is rewritten by the bulk UPDATE
        of the sync after the snapshot was taken (synchronize_session)
        WHEN the audit events of the diff are written
        THEN the UPDATE event still carries the values before the sync
        """
        role = UserRole(id=uuid4(), user_id=user.id, op_id=OP_ID, role="reader")
        roles_before = _snapshot_role_values([role])
        role.role = "editor"
        diff = RoleDiff(to_update=[(role.id, RoleEnum.editor, False)])

        await _log_role_diff(db, user, roles_before, diff)

        mock_change.assert_awaited_once_with(
            db,
            user,
            OP_ID,
            _values("reader", OP_ID, False),
            _values("editor", OP_ID, False),
        )
