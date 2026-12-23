"""Utility functions for building tree structures from flat data."""

from collections.abc import Mapping, Sequence

from app.enums.role import RoleEnum
from app.models.organisme_public import OrganismePublic
from app.models.user_role import UserRole
from app.schemas.organisme_public import OrganismePublicRecursiveChildrenResponse
from app.schemas.user_role import OrganismePublicTreeNode


def build_op_tree_from_roles(
    user_roles: Sequence[UserRole],
    parent_edges: Mapping[str, Sequence[str]] | None = None,
    child_under_first_parent_only: bool = True,
) -> list[OrganismePublicTreeNode]:
    """Build a top-down tree structure from flat user roles.

    Creates a hierarchical tree where parent OPs contain their children.
    Only root OPs (those without a parent in the user's role list) appear
    at the top level.

    The OP hierarchy is a true many-to-many relationship (an OP may have
    several parents). ``child_under_first_parent_only`` controls how such an
    OP is rendered (see below).

    Args:
        user_roles: Sequence of UserRole objects with loaded organisme_public.
        parent_edges: Optional pre-fetched {child_op_id: [parent_op_ids]} mapping.
            When provided, parent relationships are resolved from this map and
            the ORM ``organisme_public.parents`` relationship is NOT accessed.
            This avoids async lazy-loading outside the session context
            (``MissingGreenlet``) at large role volumes. When ``None`` (e.g. unit
            tests with eagerly-built objects), the map is derived from
            ``organisme_public.parents``.
        child_under_first_parent_only: When True (default), an OP with several
            parents in scope is attached only to its first parent (single-parent
            tree, no duplication). When False, the OP is attached under every
            parent it has in scope (true n-n / DAG), which may duplicate it.

    Returns:
        List of OrganismePublicTreeNode representing root OPs with nested children.

    Example:
        If user has roles on:
        - Region A (parent of Commune B)
        - Commune B (child of Region A)
        - Commune C (no parent in list)

        Returns:
        [
            OrganismePublicTreeNode(id="A", ..., children=[
                OrganismePublicTreeNode(id="B", ..., children=[])
            ]),
            OrganismePublicTreeNode(id="C", ..., children=[])
        ]
    """
    # Build a map of op_id -> (OrganismePublic, role, inherited)
    op_role_map: dict[str, tuple[OrganismePublic, RoleEnum, bool]] = {}
    for role in user_roles:
        if role.organisme_public:
            op_role_map[role.op_id] = (
                role.organisme_public,
                role.role,
                role.is_inherited,
            )

    # Build a map of op_id -> list of child op_ids (based on parent relationships)
    children_map: dict[str, list[str]] = {op_id: [] for op_id in op_role_map}

    # Track which OPs have a parent in the user's role list
    has_parent_in_list: set[str] = set()

    def _parent_ids(op_id: str, op: OrganismePublic) -> Sequence[str]:
        """Resolve parent op_ids from the pre-fetched map or the ORM relationship."""
        if parent_edges is not None:
            return parent_edges.get(op_id, [])
        return [parent.id for parent in op.parents] if op.parents else []

    for op_id, (op, _, _) in op_role_map.items():
        for parent_id in _parent_ids(op_id, op):
            if parent_id in op_role_map:
                children_map[parent_id].append(op_id)
                has_parent_in_list.add(op_id)
                if child_under_first_parent_only:
                    break  # Attach to the first in-scope parent only

    def build_node(op_id: str, ancestors: frozenset[str]) -> OrganismePublicTreeNode:
        """Recursively build a tree node for an OP.

        ``ancestors`` carries the op_ids already on the current path to break
        cycles: in n-n mode the hierarchy is a graph, so a malformed cycle
        (A → B → A) would otherwise recurse forever.
        """
        op, role, is_inherited = op_role_map[op_id]
        next_ancestors = ancestors | {op_id}
        children = [
            build_node(child_id, next_ancestors)
            for child_id in children_map[op_id]
            if child_id not in next_ancestors
        ]
        return OrganismePublicTreeNode(
            id=op.id,
            nom=op.nom,
            type_op=op.type_op,
            role=role,
            is_inherited=is_inherited,
            children=children,
        )

    # Build tree starting from root OPs (those without parent in list)
    root_op_ids = [op_id for op_id in op_role_map if op_id not in has_parent_in_list]
    return [build_node(op_id, frozenset()) for op_id in root_op_ids]


def build_op_tree_from_ops(
    ops: Sequence[OrganismePublic],
    parent_edges: Mapping[str, Sequence[str]] | None = None,
) -> OrganismePublicRecursiveChildrenResponse:
    """Build a recursive tree structure from a list of OrganismePublic objects.

    Creates a hierarchical tree where the first OP is the root and all others
    are organized as descendants based on parent-child relationships.

    Args:
        ops: Sequence of OrganismePublic objects. The first OP is considered
            the root.
        parent_edges: Optional pre-fetched {child_op_id: [parent_op_ids]}
            mapping. When provided, the ORM ``parents`` relationship is NOT
            accessed (no async lazy-load outside the session). When ``None``,
            the parents are read from ``op.parents``, which must be loaded.

    Returns:
        OrganismePublicRecursiveChildrenResponse representing the root OP with nested children.

    Example:
        If ops contains:
        - Region A (root)
        - Commune B (child of A)
        - Commune C (grandchild of A via B)

        Returns:
        OrganismePublicRecursiveChildrenResponse(
            id="A", ...,
            children=[
                OrganismePublicRecursiveChildrenResponse(
                    id="B", ...,
                    children=[
                        OrganismePublicRecursiveChildrenResponse(id="C", ..., children=None)
                    ]
                )
            ]
        )
    """
    if not ops:
        raise ValueError("ops list cannot be empty")

    root_op = ops[0]

    # Create a map of op_id -> OrganismePublic
    op_map: dict[str, OrganismePublic] = {op.id: op for op in ops}

    # Build children map (parent_id -> list of child_ids)
    children_map: dict[str, list[str]] = {op_id: [] for op_id in op_map}

    def _parent_ids(op_id: str, op: OrganismePublic) -> Sequence[str]:
        """Resolve parent op_ids from the pre-fetched map or the ORM relationship."""
        if parent_edges is not None:
            return parent_edges.get(op_id, [])
        return [parent.id for parent in op.parents] if op.parents else []

    for op_id, op in op_map.items():
        if op_id == root_op.id:
            continue  # Skip root
        for parent_id in _parent_ids(op_id, op):
            if parent_id in op_map:
                children_map[parent_id].append(op_id)
                break  # Only use first parent in the tree

    def build_node(op_id: str) -> OrganismePublicRecursiveChildrenResponse:
        """Recursively build tree node."""
        op = op_map[op_id]
        children_ids = children_map[op_id]
        children_nodes = [build_node(child_id) for child_id in children_ids]

        return OrganismePublicRecursiveChildrenResponse(
            id=op.id,
            nom=op.nom,
            type_op=op.type_op,
            siren=op.siren,
            children=children_nodes if children_nodes else None,
        )

    return build_node(root_op.id)
