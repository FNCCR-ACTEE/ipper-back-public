"""Integration tests guarding the first-connection activation against N+1 queries.

``POST /user-roles/first-connection`` cascades the chosen role to every
descendant of the OP. The descendants used to be walked one ``SELECT`` per
node, so the loading screen of the first-connection tunnel lasted seconds on
the syndicates holding more than a thousand communes. These tests pin the
bounded shape: the number of statements depends on the depth of the
hierarchy, never on the number of descendants, and the response still carries
the whole tree.
"""

from uuid import UUID

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.settings import get_cryptography_settings
from app.db.database_util import async_insert_and_commit
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.models.user import User
from app.models.user_role import UserRole
from app.utils.jwt import create_access_token

from tests.factory.user import UserFactory
from tests.utils import build_api_url
from tests.utils.sql import record_sql_statements


FIRST_CONNECTION_URL = build_api_url("user-roles/first-connection")

# SIRENs of this module: far from the hierarchies used by the other modules.
_SIREN_OFFSET = 320_000_000


async def _create_hierarchy(
    db: AsyncSession, first_siren: int, fan_out: int
) -> tuple[OrganismePublic, int]:
    """Create root → ``fan_out`` children → ``fan_out`` grandchildren each.

    Returns the root and the number of descendants (depth is always 3).
    """
    next_siren = first_siren

    def _siren() -> str:
        nonlocal next_siren
        next_siren += 1
        return f"{next_siren:09d}"

    root = OrganismePublic(id=f"{first_siren:09d}", nom="Root", type_op=TypeOpEnum.smo)
    await async_insert_and_commit(db, root)
    descendants = 0
    for child_index in range(fan_out):
        child = OrganismePublic(
            id=_siren(), nom=f"Child {child_index}", type_op=TypeOpEnum.cc
        )
        await async_insert_and_commit(db, child)
        db.add(OrganismePublicParent(parent_id=root.id, child_id=child.id))
        descendants += 1
        for grandchild_index in range(fan_out):
            grandchild = OrganismePublic(
                id=_siren(),
                nom=f"Grandchild {child_index}.{grandchild_index}",
                type_op=TypeOpEnum.commune,
            )
            await async_insert_and_commit(db, grandchild)
            db.add(OrganismePublicParent(parent_id=child.id, child_id=grandchild.id))
            descendants += 1
    await db.commit()
    return root, descendants


async def _create_pending_user(db: AsyncSession, root: OrganismePublic) -> User:
    """A pending user whose ProConnect SIRET belongs to ``root``."""
    return await UserFactory.create(
        session=db, is_pending=True, is_active=False, proconnect_siret=f"{root.id}00012"
    )


async def _confirm_perimeter(db: AsyncSession, root: OrganismePublic) -> None:
    """Record an accepted perimeter declaration for ``root``.

    The member collectivities are only opened at first connection once the
    perimeter of the OP has been confirmed.
    """
    db.add(
        DeclarationOpEnfant(
            op_id=root.id,
            enfants_actuels=[],
            enfants_cibles=[],
            status=DeclarationOpEnfantStatusEnum.accepted,
        )
    )
    await db.commit()


def _bearer(user: User) -> str:
    """Authorization header value for ``user``."""
    return f"Bearer {create_access_token(user, get_cryptography_settings())}"


def _payload(root: OrganismePublic) -> dict:
    return {
        "roleChoice": {"opId": root.id, "role": RoleEnum.admin.value},
        "cguAccepted": True,
    }


async def _inherited_role_count(db: AsyncSession, user_id: UUID) -> int:
    rows = await db.execute(
        select(UserRole.op_id).where(
            UserRole.user_id == user_id, UserRole.is_inherited.is_(True)
        )
    )
    return len(rows.all())


def _selects(statements: list[str]) -> list[str]:
    """The SELECT statements among the recorded ones (savepoints aside)."""
    return [s for s in statements if s.lstrip().upper().startswith("SELECT")]


class TestFirstConnectionQueries:
    @pytest.mark.asyncio
    async def test_query_count_does_not_grow_with_descendants(
        self,
        async_integration_client: AsyncClient,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
    ):
        """
        GIVEN two 3-level hierarchies with a confirmed perimeter, one with 6
              descendants and one with 30
        WHEN each root is attached through POST /user-roles/first-connection
        THEN both activations succeed with one inherited role per descendant,
             and the second one does not issue more statements than the first:
             the descendants are never walked one query at a time.
        """
        small_root, small_count = await _create_hierarchy(
            integration_db_session, _SIREN_OFFSET, fan_out=2
        )
        large_root, large_count = await _create_hierarchy(
            integration_db_session, _SIREN_OFFSET + 1_000, fan_out=5
        )
        await _confirm_perimeter(integration_db_session, small_root)
        await _confirm_perimeter(integration_db_session, large_root)
        small_user = await _create_pending_user(integration_db_session, small_root)
        large_user = await _create_pending_user(integration_db_session, large_root)
        # Everything the requests need is captured before the identity map is
        # dropped: an expired attribute would lazy-load outside the session.
        small = (small_user.id, _bearer(small_user), _payload(small_root))
        large = (large_user.id, _bearer(large_user), _payload(large_root))
        integration_db_session.expire_all()

        with record_sql_statements(integration_engine) as small_statements:
            response = await async_integration_client.post(
                FIRST_CONNECTION_URL,
                params={"userId": str(small[0])},
                json=small[2],
                headers={"Authorization": small[1]},
            )
        assert response.status_code == 200, response.text
        assert await _inherited_role_count(integration_db_session, small[0]) == (
            small_count
        )
        integration_db_session.expire_all()

        with record_sql_statements(integration_engine) as large_statements:
            response = await async_integration_client.post(
                FIRST_CONNECTION_URL,
                params={"userId": str(large[0])},
                json=large[2],
                headers={"Authorization": large[1]},
            )
        assert response.status_code == 200, response.text
        assert await _inherited_role_count(integration_db_session, large[0]) == (
            large_count
        )

        assert len(_selects(large_statements)) <= len(_selects(small_statements)), (
            small_statements,
            large_statements,
        )

    @pytest.mark.asyncio
    async def test_response_tree_nests_the_inherited_descendants(
        self,
        async_integration_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN a 3-level hierarchy root → 2 children → 2 grandchildren each,
              whose perimeter is confirmed
        WHEN the root is attached through POST /user-roles/first-connection
        THEN the response is the tree of the root with its direct role, every
             descendant nested under its parent with the same role inherited,
             and the user is active.
        """
        root, _ = await _create_hierarchy(
            integration_db_session, _SIREN_OFFSET + 2_000, fan_out=2
        )
        await _confirm_perimeter(integration_db_session, root)
        user = await _create_pending_user(integration_db_session, root)

        response = await async_integration_client.post(
            FIRST_CONNECTION_URL,
            params={"userId": str(user.id)},
            json=_payload(root),
            headers={"Authorization": _bearer(user)},
        )

        assert response.status_code == 200, response.text
        organismes = response.json()["organismes"]
        assert [node["id"] for node in organismes] == [root.id]
        root_node = organismes[0]
        assert root_node["role"] == RoleEnum.admin.value
        assert root_node["isInherited"] is False
        assert len(root_node["children"]) == 2
        for child in root_node["children"]:
            assert child["role"] == RoleEnum.admin.value
            assert child["isInherited"] is True
            assert len(child["children"]) == 2
            assert all(node["isInherited"] for node in child["children"])

        await integration_db_session.refresh(user)
        assert user.is_active is True
        assert user.is_pending is False

    @pytest.mark.asyncio
    async def test_children_stay_closed_until_the_perimeter_is_confirmed(
        self,
        async_integration_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN a hierarchy whose perimeter was never confirmed
        WHEN the root is attached through POST /user-roles/first-connection
             with cascadeToDescendants=true
        THEN the user is activated with the direct role on the root only: the
             member collectivities are opened by the perimeter declaration.
        """
        root, _ = await _create_hierarchy(
            integration_db_session, _SIREN_OFFSET + 3_000, fan_out=2
        )
        user = await _create_pending_user(integration_db_session, root)
        payload = _payload(root)
        payload["roleChoice"]["cascadeToDescendants"] = True

        response = await async_integration_client.post(
            FIRST_CONNECTION_URL,
            params={"userId": str(user.id)},
            json=payload,
            headers={"Authorization": _bearer(user)},
        )

        assert response.status_code == 200, response.text
        organismes = response.json()["organismes"]
        assert [node["id"] for node in organismes] == [root.id]
        assert organismes[0]["isInherited"] is False
        assert organismes[0]["children"] == []
        assert await _inherited_role_count(integration_db_session, user.id) == 0
