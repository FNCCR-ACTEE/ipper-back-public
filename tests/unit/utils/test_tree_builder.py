"""Unit tests for the tree_builder utility module."""

from uuid import uuid4

import pytest

from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user_role import UserRole
from app.utils.tree_builder import build_op_tree_from_ops, build_op_tree_from_roles


class TestBuildOpTreeFromRoles:
    """Tests for the build_op_tree_from_roles function."""

    @pytest.fixture
    def sample_user_id(self):
        """Sample user ID for testing."""
        return uuid4()

    @pytest.fixture
    def sample_parent_op(self):
        """Create a sample parent OP."""
        op = OrganismePublic(
            id="111111111",
            nom="Parent Region",
            type_op=TypeOpEnum.region,
        )
        op.parents = []
        op.children = []
        return op

    @pytest.fixture
    def sample_child_op(self, sample_parent_op):
        """Create a sample child OP with parent relationship."""
        op = OrganismePublic(
            id="222222222",
            nom="Child Commune",
            type_op=TypeOpEnum.commune,
        )
        op.parents = [sample_parent_op]
        op.children = []
        sample_parent_op.children.append(op)
        return op

    @pytest.fixture
    def sample_grandchild_op(self, sample_child_op):
        """Create a sample grandchild OP."""
        op = OrganismePublic(
            id="333333333",
            nom="Grandchild Etablissement",
            type_op=TypeOpEnum.commune,
        )
        op.parents = [sample_child_op]
        op.children = []
        sample_child_op.children.append(op)
        return op

    def test_empty_roles_returns_empty_list(self):
        """
        GIVEN: An empty list of user roles.
        WHEN: build_op_tree_from_roles is called.
        THEN: Returns an empty list.
        """
        result = build_op_tree_from_roles([])
        assert result == []

    def test_single_op_without_parent(self, sample_user_id, sample_parent_op):
        """
        GIVEN: A single user role on an OP without parent.
        WHEN: build_op_tree_from_roles is called.
        THEN: Returns a single root node with empty children.
        """
        role = UserRole(
            user_id=sample_user_id,
            op_id=sample_parent_op.id,
            role=RoleEnum.admin,
        )
        role.organisme_public = sample_parent_op

        result = build_op_tree_from_roles([role])

        assert len(result) == 1
        assert result[0].id == sample_parent_op.id
        assert result[0].nom == "Parent Region"
        assert result[0].type_op == TypeOpEnum.region
        assert result[0].role == RoleEnum.admin
        assert result[0].children == []

    def test_parent_child_creates_nested_tree(
        self, sample_user_id, sample_parent_op, sample_child_op
    ):
        """
        GIVEN: User roles on both parent and child OP.
        WHEN: build_op_tree_from_roles is called.
        THEN: Returns parent at root level with child nested inside.
        """
        parent_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_parent_op.id,
            role=RoleEnum.admin,
        )
        parent_role.organisme_public = sample_parent_op

        child_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_child_op.id,
            role=RoleEnum.editor,
        )
        child_role.organisme_public = sample_child_op

        result = build_op_tree_from_roles([parent_role, child_role])

        # Only parent should be at root level
        assert len(result) == 1
        assert result[0].id == sample_parent_op.id
        assert result[0].role == RoleEnum.admin

        # Child should be nested inside parent
        assert len(result[0].children) == 1
        assert result[0].children[0].id == sample_child_op.id
        assert result[0].children[0].role == RoleEnum.editor
        assert result[0].children[0].children == []

    def test_three_level_hierarchy(
        self, sample_user_id, sample_parent_op, sample_child_op, sample_grandchild_op
    ):
        """
        GIVEN: User roles on parent, child, and grandchild OPs.
        WHEN: build_op_tree_from_roles is called.
        THEN: Returns proper 3-level nested tree structure.
        """
        parent_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_parent_op.id,
            role=RoleEnum.admin,
        )
        parent_role.organisme_public = sample_parent_op

        child_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_child_op.id,
            role=RoleEnum.editor,
        )
        child_role.organisme_public = sample_child_op

        grandchild_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_grandchild_op.id,
            role=RoleEnum.editor,
        )
        grandchild_role.organisme_public = sample_grandchild_op

        result = build_op_tree_from_roles([parent_role, child_role, grandchild_role])

        # Only parent at root
        assert len(result) == 1
        assert result[0].id == sample_parent_op.id

        # Child nested in parent
        assert len(result[0].children) == 1
        assert result[0].children[0].id == sample_child_op.id

        # Grandchild nested in child
        assert len(result[0].children[0].children) == 1
        assert result[0].children[0].children[0].id == sample_grandchild_op.id

    def test_child_without_parent_role_is_root(self, sample_user_id, sample_child_op):
        """
        GIVEN: User role only on child OP (no role on parent).
        WHEN: build_op_tree_from_roles is called.
        THEN: Child appears at root level since parent is not in user's role list.
        """
        child_role = UserRole(
            user_id=sample_user_id,
            op_id=sample_child_op.id,
            role=RoleEnum.editor,
        )
        child_role.organisme_public = sample_child_op

        result = build_op_tree_from_roles([child_role])

        # Child should be at root level since parent is not in role list
        assert len(result) == 1
        assert result[0].id == sample_child_op.id
        assert result[0].children == []

    def test_multiple_root_ops(self, sample_user_id):
        """
        GIVEN: User roles on multiple unrelated OPs.
        WHEN: build_op_tree_from_roles is called.
        THEN: All OPs appear at root level.
        """
        op1 = OrganismePublic(
            id="444444444",
            nom="OP One",
            type_op=TypeOpEnum.commune,
        )
        op1.parents = []

        op2 = OrganismePublic(
            id="555555555",
            nom="OP Two",
            type_op=TypeOpEnum.region,
        )
        op2.parents = []

        role1 = UserRole(
            user_id=sample_user_id,
            op_id=op1.id,
            role=RoleEnum.admin,
        )
        role1.organisme_public = op1

        role2 = UserRole(
            user_id=sample_user_id,
            op_id=op2.id,
            role=RoleEnum.editor,
        )
        role2.organisme_public = op2

        result = build_op_tree_from_roles([role1, role2])

        # Both should be at root level
        assert len(result) == 2
        root_ids = {node.id for node in result}
        assert root_ids == {"444444444", "555555555"}

    def test_role_without_organisme_public_is_skipped(self, sample_user_id):
        """
        GIVEN: A user role where organisme_public is None.
        WHEN: build_op_tree_from_roles is called.
        THEN: That role is skipped (not included in result).
        """
        role = UserRole(
            user_id=sample_user_id,
            op_id="666666666",
            role=RoleEnum.admin,
        )
        role.organisme_public = None

        result = build_op_tree_from_roles([role])

        assert result == []


class TestBuildOpTreeFromRolesMultiParent:
    """Tests for n-n / DAG handling via child_under_first_parent_only."""

    @staticmethod
    def _role(user_id, op_id, role=RoleEnum.editor):
        """Build a UserRole with a minimal attached OrganismePublic."""
        op = OrganismePublic(
            id=op_id,
            nom=f"OP {op_id}",
            type_op=TypeOpEnum.commune,
        )
        user_role = UserRole(user_id=user_id, op_id=op_id, role=role)
        user_role.organisme_public = op
        return user_role

    def test_first_parent_only_attaches_child_once(self):
        """
        GIVEN: A child OP with two in-scope parents A and B.
        WHEN: build_op_tree_from_roles is called with child_under_first_parent_only=True.
        THEN: The child is nested under exactly one parent (the first), not duplicated.
        """
        user_id = uuid4()
        roles = [
            self._role(user_id, "AAA"),
            self._role(user_id, "BBB"),
            self._role(user_id, "CCC"),
        ]
        # Child CCC has two parents in scope: AAA and BBB
        parent_edges = {"CCC": ["AAA", "BBB"]}

        result = build_op_tree_from_roles(
            roles, parent_edges=parent_edges, child_under_first_parent_only=True
        )

        # Roots: AAA and BBB (CCC has an in-scope parent → not a root)
        roots = {node.id: node for node in result}
        assert set(roots) == {"AAA", "BBB"}

        # CCC nested only under its first parent (AAA), absent from BBB
        assert [c.id for c in roots["AAA"].children] == ["CCC"]
        assert roots["BBB"].children == []

    def test_all_parents_mode_duplicates_child_under_each_parent(self):
        """
        GIVEN: A child OP with two in-scope parents A and B.
        WHEN: build_op_tree_from_roles is called with child_under_first_parent_only=False.
        THEN: The child appears under BOTH parents (true n-n / DAG).
        """
        user_id = uuid4()
        roles = [
            self._role(user_id, "AAA"),
            self._role(user_id, "BBB"),
            self._role(user_id, "CCC"),
        ]
        parent_edges = {"CCC": ["AAA", "BBB"]}

        result = build_op_tree_from_roles(
            roles, parent_edges=parent_edges, child_under_first_parent_only=False
        )

        roots = {node.id: node for node in result}
        assert set(roots) == {"AAA", "BBB"}

        # CCC nested under each parent
        assert [c.id for c in roots["AAA"].children] == ["CCC"]
        assert [c.id for c in roots["BBB"].children] == ["CCC"]

    def test_cycle_does_not_recurse_infinitely(self):
        """
        GIVEN: A malformed cyclic relationship A -> B -> A (both in scope).
        WHEN: build_op_tree_from_roles is called in DAG mode.
        THEN: Building terminates (cycle is broken) without infinite recursion.
        """
        user_id = uuid4()
        roles = [
            self._role(user_id, "AAA"),
            self._role(user_id, "BBB"),
        ]
        # A is parent of B AND B is parent of A → cycle
        parent_edges = {"BBB": ["AAA"], "AAA": ["BBB"]}

        result = build_op_tree_from_roles(
            roles, parent_edges=parent_edges, child_under_first_parent_only=False
        )

        # Every node has an in-scope parent → no root → empty result,
        # but crucially the call returns instead of recursing forever.
        assert isinstance(result, list)


class TestBuildOpTreeFromOps:
    """Tests for the build_op_tree_from_ops function."""

    @pytest.fixture
    def sample_parent_op(self):
        """Create a sample parent OP."""
        op = OrganismePublic(
            id="111111111",
            nom="Parent Region",
            type_op=TypeOpEnum.region,
        )
        op.parents = []
        op.children = []
        return op

    @pytest.fixture
    def sample_child_op(self, sample_parent_op):
        """Create a sample child OP with parent relationship."""
        op = OrganismePublic(
            id="222222222",
            nom="Child Commune",
            type_op=TypeOpEnum.commune,
        )
        op.parents = [sample_parent_op]
        op.children = []
        sample_parent_op.children.append(op)
        return op

    @pytest.fixture
    def sample_grandchild_op(self, sample_child_op):
        """Create a sample grandchild OP."""
        op = OrganismePublic(
            id="333333333",
            nom="Grandchild Etablissement",
            type_op=TypeOpEnum.commune,
        )
        op.parents = [sample_child_op]
        op.children = []
        sample_child_op.children.append(op)
        return op

    def test_empty_ops_raises_error(self):
        """
        GIVEN: An empty list of OPs.
        WHEN: build_op_tree_from_ops is called.
        THEN: Raises ValueError.
        """
        with pytest.raises(ValueError, match="ops list cannot be empty"):
            build_op_tree_from_ops([])

    def test_single_op_without_children(self, sample_parent_op):
        """
        GIVEN: A single OP without children.
        WHEN: build_op_tree_from_ops is called.
        THEN: Returns root node with no children.
        """
        result = build_op_tree_from_ops([sample_parent_op])

        assert result.id == sample_parent_op.id
        assert result.nom == "Parent Region"
        assert result.type_op == TypeOpEnum.region
        assert result.siren == "111111111"  # siren is derived from id
        assert result.children is None

    def test_parent_child_creates_nested_tree(self, sample_parent_op, sample_child_op):
        """
        GIVEN: A list with parent and child OP.
        WHEN: build_op_tree_from_ops is called.
        THEN: Returns parent at root with child nested inside.
        """
        result = build_op_tree_from_ops([sample_parent_op, sample_child_op])

        # Root should be parent
        assert result.id == sample_parent_op.id
        assert result.nom == "Parent Region"

        # Child should be nested
        assert result.children is not None
        assert len(result.children) == 1
        assert result.children[0].id == sample_child_op.id
        assert result.children[0].nom == "Child Commune"
        assert result.children[0].children is None

    def test_three_level_hierarchy(
        self, sample_parent_op, sample_child_op, sample_grandchild_op
    ):
        """
        GIVEN: A list with parent, child, and grandchild OPs.
        WHEN: build_op_tree_from_ops is called.
        THEN: Returns proper 3-level nested tree structure.
        """
        result = build_op_tree_from_ops(
            [sample_parent_op, sample_child_op, sample_grandchild_op]
        )

        # Root is parent
        assert result.id == sample_parent_op.id

        # Child nested in parent
        assert result.children is not None
        assert len(result.children) == 1
        assert result.children[0].id == sample_child_op.id

        # Grandchild nested in child
        assert result.children[0].children is not None
        assert len(result.children[0].children) == 1
        assert result.children[0].children[0].id == sample_grandchild_op.id
        assert result.children[0].children[0].children is None

    def test_first_op_is_always_root(self, sample_child_op, sample_parent_op):
        """
        GIVEN: A list where child is first, parent is second.
        WHEN: build_op_tree_from_ops is called.
        THEN: First OP (child) is used as root.
        """
        result = build_op_tree_from_ops([sample_child_op, sample_parent_op])

        # Child should be root (first in list)
        assert result.id == sample_child_op.id
        assert result.nom == "Child Commune"

        # Parent should NOT be in children (child cannot have parent as child)
        assert result.children is None

    def test_multiple_children_same_parent(self, sample_parent_op):
        """
        GIVEN: A parent with multiple children.
        WHEN: build_op_tree_from_ops is called.
        THEN: All children are nested under parent.
        """
        child1 = OrganismePublic(
            id="222222222",
            nom="Child 1",
            type_op=TypeOpEnum.commune,
        )
        child1.parents = [sample_parent_op]
        child1.children = []

        child2 = OrganismePublic(
            id="333333333",
            nom="Child 2",
            type_op=TypeOpEnum.commune,
        )
        child2.parents = [sample_parent_op]
        child2.children = []

        sample_parent_op.children = [child1, child2]

        result = build_op_tree_from_ops([sample_parent_op, child1, child2])

        # Root is parent
        assert result.id == sample_parent_op.id

        # Both children should be present
        assert result.children is not None
        assert len(result.children) == 2
        child_ids = {child.id for child in result.children}
        assert child_ids == {"222222222", "333333333"}

    def test_op_without_parents_in_list(self, sample_parent_op):
        """
        GIVEN: A child OP whose parent is NOT in the list.
        WHEN: build_op_tree_from_ops is called.
        THEN: Child has no nested children (parent not processed).
        """
        child = OrganismePublic(
            id="222222222",
            nom="Orphan Child",
            type_op=TypeOpEnum.commune,
        )
        # Child has a parent, but parent is not in the ops list
        child.parents = [sample_parent_op]
        child.children = []

        # Only child in list (parent not included)
        result = build_op_tree_from_ops([child])

        assert result.id == child.id
        assert result.nom == "Orphan Child"
        assert result.children is None  # No children since parent not in list

    def test_parent_edges_replace_the_orm_relationship(self, sample_parent_op):
        """
        GIVEN: OPs whose ``parents`` relationship is NOT populated, and a
               pre-fetched {child: [parents]} map describing the hierarchy.
        WHEN: build_op_tree_from_ops is called with that map.
        THEN: The tree is built from the map alone, first in-scope parent wins.
        """
        child = OrganismePublic(id="222222222", nom="Child", type_op=TypeOpEnum.cc)
        grandchild = OrganismePublic(
            id="333333333", nom="Grandchild", type_op=TypeOpEnum.commune
        )
        parent_edges = {
            child.id: [sample_parent_op.id],
            # Out-of-scope parent first: skipped, the in-scope one is used.
            grandchild.id: ["000000000", child.id],
        }

        result = build_op_tree_from_ops(
            [sample_parent_op, child, grandchild], parent_edges=parent_edges
        )

        assert result.id == sample_parent_op.id
        assert [node.id for node in result.children] == [child.id]
        assert [node.id for node in result.children[0].children] == [grandchild.id]
        assert result.children[0].children[0].children is None
