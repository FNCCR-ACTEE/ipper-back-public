"""Integration tests for the descendant traversal of the OP hierarchy.

The role cascade (first connection, POST/PATCH/DELETE user-roles, batch) and
the recursive tree of ``GET /organismes-publics/{siren}/tree`` all walk the
descendants of an OP. The walk used to issue one ``SELECT`` per descendant,
which took seconds on the syndicates holding more than a thousand communes.
These tests pin the bounded shape: the number of statements depends on the
depth of the hierarchy, never on the number of descendants.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.services.organisme_public import (
    get_all_descendant_op_ids,
    retrieve_op_by_siren_with_all_descendants,
)

from tests.utils.sql import record_sql_statements


def _selects(statements: list[str]) -> list[str]:
    """The SELECT statements among the recorded ones (savepoints aside)."""
    return [s for s in statements if s.lstrip().upper().startswith("SELECT")]


def _reads_only_the_edges(statements: list[str]) -> bool:
    """True when every recorded SELECT reads ``organisme_public_parents`` alone."""
    return all(
        "FROM organisme_public_parents" in s and "FROM organisme_public " not in s
        for s in _selects(statements)
    )


async def _add_leaves(
    db: AsyncSession, parent: OrganismePublic, count: int, first_siren: int
) -> None:
    """Attach ``count`` new commune leaves under ``parent``."""
    for index in range(count):
        leaf = OrganismePublic(
            id=f"{first_siren + index:09d}",
            nom=f"Leaf {index}",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(db, leaf)
        db.add(OrganismePublicParent(parent_id=parent.id, child_id=leaf.id))
    await db.commit()


class TestGetAllDescendantOpIds:
    @pytest.mark.asyncio
    async def test_diamond_yields_each_descendant_once_without_the_root(
        self, integration_db_session: AsyncSession, diamond_op_hierarchy: dict
    ):
        """
        GIVEN a diamond DAG P → A, P → B, A → D, B → D
        WHEN the descendants of P are requested
        THEN A, B and D are returned once each, sorted, and P is absent.
        """
        parent = diamond_op_hierarchy["parent"]

        result = await get_all_descendant_op_ids(integration_db_session, parent.id)

        assert result == sorted(
            [
                diamond_op_hierarchy["child_a"].id,
                diamond_op_hierarchy["child_b"].id,
                diamond_op_hierarchy["grandchild"].id,
            ]
        )

    @pytest.mark.asyncio
    async def test_issues_one_edges_query_per_level(
        self,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
        op_hierarchy: dict,
    ):
        """
        GIVEN a 3-level hierarchy parent → child → grandchild
        WHEN the descendants of the parent are requested
        THEN only the association table is read, once per level plus the
             empty level that ends the walk, and no OP row is loaded.
        """
        parent = op_hierarchy["parent"]

        with record_sql_statements(integration_engine) as statements:
            result = await get_all_descendant_op_ids(integration_db_session, parent.id)

        assert result == [op_hierarchy["child"].id, op_hierarchy["grandchild"].id]
        assert len(_selects(statements)) == 3, statements
        assert _reads_only_the_edges(statements), statements

    @pytest.mark.asyncio
    async def test_query_count_does_not_grow_with_the_number_of_descendants(
        self,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
        op_hierarchy: dict,
    ):
        """
        GIVEN a 3-level hierarchy
        WHEN 20 extra leaves are added under the child and the descendants of
             the parent are requested again
        THEN the number of statements is unchanged (same depth).
        """
        parent = op_hierarchy["parent"]
        with record_sql_statements(integration_engine) as before:
            await get_all_descendant_op_ids(integration_db_session, parent.id)

        await _add_leaves(
            integration_db_session, op_hierarchy["child"], 20, first_siren=300_000_100
        )

        with record_sql_statements(integration_engine) as after:
            result = await get_all_descendant_op_ids(integration_db_session, parent.id)

        assert len(result) == 22
        assert len(after) == len(before), (before, after)

    @pytest.mark.asyncio
    async def test_terminates_on_a_cycle_and_never_returns_the_root(
        self, integration_db_session: AsyncSession, op_hierarchy: dict
    ):
        """
        GIVEN a 3-level hierarchy with a malformed edge grandchild → parent
        WHEN the descendants of the parent are requested
        THEN the walk terminates and the parent is not its own descendant.
        """
        parent = op_hierarchy["parent"]
        integration_db_session.add(
            OrganismePublicParent(
                parent_id=op_hierarchy["grandchild"].id, child_id=parent.id
            )
        )
        await integration_db_session.commit()

        result = await get_all_descendant_op_ids(integration_db_session, parent.id)

        assert result == [op_hierarchy["child"].id, op_hierarchy["grandchild"].id]


class TestRetrieveOpTree:
    @pytest.mark.asyncio
    async def test_diamond_descendant_appears_once_under_its_first_parent(
        self, integration_db_session: AsyncSession, diamond_op_hierarchy: dict
    ):
        """
        GIVEN a diamond DAG P → A, P → B, A → D, B → D
        WHEN the recursive tree of P is built
        THEN D is nested once, under A (first parent by id), and B has no children.
        """
        parent = diamond_op_hierarchy["parent"]

        tree = await retrieve_op_by_siren_with_all_descendants(
            integration_db_session, parent.id
        )

        children = {node.id: node for node in tree.children}
        assert set(children) == {
            diamond_op_hierarchy["child_a"].id,
            diamond_op_hierarchy["child_b"].id,
        }
        child_a = children[diamond_op_hierarchy["child_a"].id]
        assert [node.id for node in child_a.children] == [
            diamond_op_hierarchy["grandchild"].id
        ]
        assert children[diamond_op_hierarchy["child_b"].id].children is None

    @pytest.mark.asyncio
    async def test_query_count_does_not_grow_with_the_number_of_descendants(
        self,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
        op_hierarchy: dict,
    ):
        """
        GIVEN a 3-level hierarchy
        WHEN 20 extra leaves are added under the child and the tree is rebuilt
        THEN the number of statements is unchanged and every leaf is nested
             under the child.
        """
        parent_id = op_hierarchy["parent"].id
        child_id = op_hierarchy["child"].id
        with record_sql_statements(integration_engine) as before:
            await retrieve_op_by_siren_with_all_descendants(
                integration_db_session, parent_id
            )

        await _add_leaves(
            integration_db_session, op_hierarchy["child"], 20, first_siren=300_000_200
        )
        # Drop the identity map so the rows are really re-read (and not served
        # from the objects already loaded by the first call).
        integration_db_session.expire_all()

        with record_sql_statements(integration_engine) as after:
            tree = await retrieve_op_by_siren_with_all_descendants(
                integration_db_session, parent_id
            )

        assert len(_selects(after)) == len(_selects(before)), (before, after)
        child_node = tree.children[0]
        assert child_node.id == child_id
        assert len(child_node.children) == 21
