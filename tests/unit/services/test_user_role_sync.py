"""Unit tests for declarative role sync pure functions.

Tests build_desired_state() and diff_roles() using GIVEN/WHEN/THEN structure.
"""

import uuid

from app.enums.role import RoleEnum
from app.models.user_role import UserRole
from app.schemas.user_role import RoleAssignmentRequest
from app.services.user_role import (
    DesiredRole,
    build_desired_state,
    build_inferred_role_choices,
    diff_roles,
    infer_cascade,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_role_choice(
    op_id: str | None = None,
    role: str = "admin",
    cascade: bool = True,
) -> RoleAssignmentRequest:
    """Create a RoleAssignmentRequest for testing."""
    return RoleAssignmentRequest(
        op_id=op_id,
        role=RoleEnum(role),
        cascade_to_descendants=cascade,
    )


def _make_user_role(
    op_id: str | None = None,
    role: str = "admin",
    is_inherited: bool = False,
) -> UserRole:
    """Create a mock UserRole ORM object for testing."""
    ur = UserRole(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        op_id=op_id,
        role=role,
        is_inherited=is_inherited,
    )
    return ur


# ===========================================================================
# build_desired_state tests
# ===========================================================================


class TestBuildDesiredState:
    """Tests for build_desired_state()."""

    def test_single_explicit_no_cascade(self):
        """GIVEN a single role with cascade=False and descendants available
        WHEN build_desired_state is called
        THEN only the explicit role appears, no inherited roles
        """
        items = [_make_role_choice(op_id="111111111", role="admin", cascade=False)]
        descendant_map = {"111111111": ["222222222", "333333333"]}

        result = build_desired_state(items, descendant_map)

        assert len(result) == 1
        assert "111111111" in result
        assert result["111111111"].role == RoleEnum.admin
        assert result["111111111"].is_inherited is False

    def test_single_explicit_with_cascade(self):
        """GIVEN a single role with cascade=True and 2 descendants
        WHEN build_desired_state is called
        THEN explicit + 2 inherited roles appear
        """
        items = [_make_role_choice(op_id="111111111", role="admin", cascade=True)]
        descendant_map = {"111111111": ["222222222", "333333333"]}

        result = build_desired_state(items, descendant_map)

        assert len(result) == 3
        assert result["111111111"].is_inherited is False
        assert result["222222222"].is_inherited is True
        assert result["222222222"].role == RoleEnum.admin
        assert result["333333333"].is_inherited is True
        assert result["333333333"].role == RoleEnum.admin

    def test_explicit_overrides_inherited(self):
        """GIVEN op_A(admin, cascade=True) with descendants [op_B, op_C],
              and op_B also explicit (editor, cascade=False)
        WHEN build_desired_state is called
        THEN op_A=admin(explicit), op_B=editor(explicit, not overridden by A's cascade),
             op_C=admin(inherited from A)
        """
        items = [
            _make_role_choice(op_id="111111111", role="admin", cascade=True),
            _make_role_choice(op_id="222222222", role="editor", cascade=False),
        ]
        # op_A has two descendants: op_B and op_C (both direct children of A)
        descendant_map = {
            "111111111": ["222222222", "333333333"],
        }

        result = build_desired_state(items, descendant_map)

        assert result["111111111"].role == RoleEnum.admin
        assert result["111111111"].is_inherited is False
        # op_B is explicit in payload → keeps its own role, not inherited from A
        assert result["222222222"].role == RoleEnum.editor
        assert result["222222222"].is_inherited is False
        # op_C is NOT explicit → receives admin inherited from A
        assert result["333333333"].role == RoleEnum.admin
        assert result["333333333"].is_inherited is True

    def test_explicit_cuts_chain(self):
        """GIVEN op_A(admin, cascade=True) and op_B child of A (editor, cascade=True)
        WHEN build_desired_state is called
        THEN op_B's descendants get editor (from B), not admin (from A)
        """
        items = [
            _make_role_choice(op_id="111111111", role="admin", cascade=True),
            _make_role_choice(op_id="222222222", role="editor", cascade=True),
        ]
        # A's descendants: B + grandchild
        # B's descendants: grandchild
        descendant_map = {
            "111111111": ["222222222", "333333333"],
            "222222222": ["333333333"],
        }

        result = build_desired_state(items, descendant_map)

        assert result["111111111"].role == RoleEnum.admin
        assert result["222222222"].role == RoleEnum.editor
        assert result["222222222"].is_inherited is False
        # Grandchild gets editor from B (last writer wins, B processed after A)
        assert result["333333333"].role == RoleEnum.editor
        assert result["333333333"].is_inherited is True

    def test_global_role_no_cascade(self):
        """GIVEN a global role (ipper_admin)
        WHEN build_desired_state is called
        THEN only (None, ipper_admin) appears, no cascade
        """
        items = [_make_role_choice(op_id=None, role="ipper_admin", cascade=True)]
        descendant_map = {}

        result = build_desired_state(items, descendant_map)

        assert len(result) == 1
        assert None in result
        assert result[None].role == RoleEnum.ipper_admin
        assert result[None].is_inherited is False

    def test_empty_payload(self):
        """GIVEN no roles in payload
        WHEN build_desired_state is called
        THEN empty dict returned
        """
        result = build_desired_state([], {})

        assert result == {}

    def test_cascade_false_skips_descendants(self):
        """GIVEN a role with cascade=False and descendant_map has entries
        WHEN build_desired_state is called
        THEN only the explicit role, no inherited
        """
        items = [_make_role_choice(op_id="111111111", role="editor", cascade=False)]
        descendant_map = {"111111111": ["222222222", "333333333", "444444444"]}

        result = build_desired_state(items, descendant_map)

        assert len(result) == 1
        assert "111111111" in result


# ===========================================================================
# diff_roles tests
# ===========================================================================


class TestDiffRoles:
    """Tests for diff_roles()."""

    def test_all_inserts(self):
        """GIVEN desired has 3 roles and current is empty
        WHEN diff_roles is called
        THEN 3 inserts, 0 updates, 0 deletes
        """
        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=False
            ),
            "222222222": DesiredRole(
                op_id="222222222", role=RoleEnum.editor, is_inherited=True
            ),
            None: DesiredRole(
                op_id=None, role=RoleEnum.ipper_admin, is_inherited=False
            ),
        }

        diff = diff_roles(desired, [])

        assert len(diff.to_insert) == 3
        assert len(diff.to_update) == 0
        assert len(diff.to_delete) == 0

    def test_all_deletes(self):
        """GIVEN desired is empty and current has 3 roles
        WHEN diff_roles is called
        THEN 0 inserts, 0 updates, 3 deletes
        """
        current = [
            _make_user_role(op_id="111111111", role="admin"),
            _make_user_role(op_id="222222222", role="editor"),
            _make_user_role(op_id=None, role="ipper_admin"),
        ]

        diff = diff_roles({}, current)

        assert len(diff.to_insert) == 0
        assert len(diff.to_update) == 0
        assert len(diff.to_delete) == 3

    def test_update_is_inherited(self):
        """GIVEN same (op_id, role) but is_inherited flipped
        WHEN diff_roles is called
        THEN 1 update
        """
        current_role = _make_user_role(
            op_id="111111111", role="admin", is_inherited=False
        )
        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=True
            ),
        }

        diff = diff_roles(desired, [current_role])

        assert len(diff.to_insert) == 0
        assert len(diff.to_update) == 1
        assert diff.to_update[0] == (current_role.id, RoleEnum.admin, True)
        assert len(diff.to_delete) == 0

    def test_update_role(self):
        """GIVEN same op_id but different role
        WHEN diff_roles is called
        THEN 1 update with new role
        """
        current_role = _make_user_role(
            op_id="111111111", role="editor", is_inherited=False
        )
        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=False
            ),
        }

        diff = diff_roles(desired, [current_role])

        assert len(diff.to_update) == 1
        assert diff.to_update[0] == (current_role.id, RoleEnum.admin, False)

    def test_idempotent_no_changes(self):
        """GIVEN desired == current
        WHEN diff_roles is called
        THEN all lists are empty
        """
        current_role = _make_user_role(
            op_id="111111111", role="admin", is_inherited=False
        )
        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=False
            ),
        }

        diff = diff_roles(desired, [current_role])

        assert len(diff.to_insert) == 0
        assert len(diff.to_update) == 0
        assert len(diff.to_delete) == 0

    def test_mixed_operations(self):
        """GIVEN add 1, remove 1, update 1, keep 1
        WHEN diff_roles is called
        THEN correct split
        """
        keep = _make_user_role(op_id="111111111", role="admin", is_inherited=False)
        to_remove = _make_user_role(
            op_id="222222222", role="editor", is_inherited=False
        )
        to_update = _make_user_role(op_id="333333333", role="editor", is_inherited=True)

        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=False
            ),  # keep
            "333333333": DesiredRole(
                op_id="333333333", role=RoleEnum.admin, is_inherited=False
            ),  # update role+inherited
            "444444444": DesiredRole(
                op_id="444444444", role=RoleEnum.editor, is_inherited=True
            ),  # insert
        }

        diff = diff_roles(desired, [keep, to_remove, to_update])

        assert len(diff.to_insert) == 1
        assert diff.to_insert[0].op_id == "444444444"
        assert len(diff.to_update) == 1
        assert diff.to_update[0][0] == to_update.id
        assert len(diff.to_delete) == 1
        assert diff.to_delete[0] == to_remove.id


# ===========================================================================
# diff_roles tests — caller perimeter (deletable_op_ids)
# ===========================================================================


class TestDiffRolesWithPerimeter:
    """Tests for diff_roles() when the caller is scoped to a set of OPs."""

    def test_deletions_are_bounded_to_the_perimeter(self):
        """GIVEN current roles on an administered OP, a foreign OP and a global one
        WHEN diff_roles is called with the administered OP as perimeter
        THEN only the administered role is deleted
        """
        in_scope = _make_user_role(op_id="111111111", role="admin")
        foreign = _make_user_role(op_id="222222222", role="admin")
        global_role = _make_user_role(op_id=None, role="ipper_admin")

        diff = diff_roles({}, [in_scope, foreign, global_role], {"111111111"})

        assert diff.to_delete == [in_scope.id]

    def test_empty_perimeter_protects_every_role(self):
        """GIVEN a caller with no manageable OP
        WHEN diff_roles is called with an empty perimeter
        THEN nothing is deleted
        """
        current = [_make_user_role(op_id="111111111", role="admin")]

        diff = diff_roles({}, current, set())

        assert diff.to_delete == []

    def test_no_perimeter_keeps_declarative_full_replacement(self):
        """GIVEN no perimeter (global admin caller)
        WHEN diff_roles is called with an empty desired state
        THEN every current role is deleted
        """
        first = _make_user_role(op_id="111111111", role="admin")
        second = _make_user_role(op_id=None, role="ipper_admin")

        diff = diff_roles({}, [first, second], None)

        assert set(diff.to_delete) == {first.id, second.id}

    def test_perimeter_does_not_block_inserts_or_updates(self):
        """GIVEN a desired role on an administered OP with a changed role
        WHEN diff_roles is called with that OP as perimeter
        THEN the role is updated (perimeter only bounds deletions)
        """
        current_role = _make_user_role(op_id="111111111", role="editor")
        desired = {
            "111111111": DesiredRole(
                op_id="111111111", role=RoleEnum.admin, is_inherited=False
            ),
        }

        diff = diff_roles(desired, [current_role], {"111111111"})

        assert diff.to_update == [(current_role.id, RoleEnum.admin, False)]
        assert diff.to_delete == []


# ===========================================================================
# Hierarchy change resync: cascade inference (IS-1923)
# ===========================================================================


class TestInferCascade:
    """Tests for infer_cascade (cascade flag read back from inherited rows)."""

    def test_no_children_defaults_to_true(self):
        """GIVEN an OP without children before the change
        WHEN the cascade of a direct role on it is inferred
        THEN the product default (cascade) applies."""
        assert infer_cascade([], set()) is True

    def test_inherited_row_on_one_child_is_true(self):
        """GIVEN the user holds an inherited row on one of the OP's children
        WHEN the cascade is inferred
        THEN the direct role is considered cascading."""
        assert infer_cascade(["A", "B"], {"B", "Z"}) is True

    def test_no_inherited_row_on_children_is_false(self):
        """GIVEN children exist but the user holds no inherited row on any of them
        WHEN the cascade is inferred
        THEN the direct role is considered non-cascading."""
        assert infer_cascade(["A", "B"], {"Z"}) is False
        assert infer_cascade(["A", "B"], set()) is False


class TestBuildInferredRoleChoices:
    """Tests for build_inferred_role_choices (direct rows -> RoleAssignmentRequest list)."""

    def test_skips_global_rows(self):
        """GIVEN a global row and an OP-scoped direct row
        WHEN the choices are rebuilt
        THEN only the OP-scoped row yields a choice."""
        rows = [
            _make_user_role(None, "ipper_admin"),
            _make_user_role("100000001", "admin"),
        ]

        choices = build_inferred_role_choices(rows, set(), {}, {})

        assert [c.op_id for c in choices] == ["100000001"]
        assert choices[0].role == RoleEnum.admin

    def test_uses_children_by_op_for_inference(self):
        """GIVEN children_by_op holds the former children of the changed OP
        WHEN the choices are rebuilt
        THEN the cascade is inferred from those children, not from the new ones."""
        rows = [_make_user_role("100000004", "admin")]

        with_evidence = build_inferred_role_choices(
            rows, {"100000001"}, {"100000004": ["100000001", "100000002"]}, {}
        )
        without_evidence = build_inferred_role_choices(
            rows, {"100000005"}, {"100000004": ["100000001", "100000002"]}, {}
        )

        assert with_evidence[0].cascade_to_descendants is True
        assert without_evidence[0].cascade_to_descendants is False

    def test_cascading_op_ids_bypass_the_inference(self):
        """GIVEN a direct row without any inherited row on the children of its OP
        WHEN the choices are rebuilt with that OP in cascading_op_ids
        THEN the row cascades, while a row on another OP is still inferred."""
        rows = [
            _make_user_role("100000004", "admin"),
            _make_user_role("100000006", "editor"),
        ]
        children_by_op = {"100000004": ["100000001"], "100000006": ["100000007"]}

        choices = build_inferred_role_choices(
            rows, set(), children_by_op, {}, cascading_op_ids=frozenset({"100000004"})
        )

        by_op = {c.op_id: c.cascade_to_descendants for c in choices}
        assert by_op == {"100000004": True, "100000006": False}

    def test_orders_descendant_item_after_ancestor_item(self):
        """GIVEN direct rows on A and on B, B being below A
        WHEN the choices are rebuilt
        THEN A comes first whatever the input order."""
        rows = [
            _make_user_role("100000002", "admin"),
            _make_user_role("100000001", "editor"),
        ]
        closure = {"100000001": {"100000002", "100000003"}, "100000002": {"100000003"}}

        choices = build_inferred_role_choices(rows, set(), {}, closure)

        assert [c.op_id for c in choices] == ["100000001", "100000002"]

    def test_closest_explicit_wins_through_build_desired_state(self):
        """GIVEN A editor (cascade) above B admin (cascade) above X
        WHEN the choices feed build_desired_state
        THEN X inherits admin from B, the closest explicit ancestor."""
        rows = [
            _make_user_role("100000002", "admin"),
            _make_user_role("100000001", "editor"),
        ]
        closure = {"100000001": {"100000002", "100000003"}, "100000002": {"100000003"}}

        choices = build_inferred_role_choices(rows, set(), {}, closure)
        desired = build_desired_state(
            choices,
            {"100000001": ["100000002", "100000003"], "100000002": ["100000003"]},
        )

        assert desired["100000003"] == DesiredRole(
            op_id="100000003", role=RoleEnum.admin, is_inherited=True
        )
        assert desired["100000002"].is_inherited is False
