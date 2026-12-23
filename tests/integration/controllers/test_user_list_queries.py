"""Integration tests guarding the users listing against N+1 queries (Sentry).

``GET /users`` returns, for every listed user, its roles with their OP detail
(``opDetail``). The OP detail used to be eager-loaded with a chained
``selectinload(User.roles).selectinload(UserRole.organisme_public)``: SQLAlchemy
resolves such a load with its own
``SELECT ... FROM organisme_public WHERE organisme_public.id IN (...)`` query,
split into chunks of 500 ids (``SelectInLoader._chunksize``). A user holding
roles on hundreds of OPs — a role cascaded to every descendant OP is common in
production — therefore triggered a *series* of identical queries, which is the
N+1 Sentry reported on this endpoint.

These tests reproduce that shape and assert the OP detail now travels with the
roles query:
- no dedicated ``organisme_public`` lookup is issued any more;
- the number of statements does not grow with the number of roles.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from httpx import AsyncClient
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_role import UserRole

from tests.factory.user import UserFactory
from tests.utils import build_api_url


USERS_URL = build_api_url("users")

# Well above SQLAlchemy's selectin chunk size (500 ids): the old chained
# selectinload() emitted one ``SELECT ... FROM organisme_public WHERE id IN``
# statement per chunk of 500 OP ids.
MANY_ROLES = 600

# OP ids of this test module: 9-char SIRENs far from the fixtures used elsewhere.
_SIREN_OFFSET = 700_000_000


def _op_id(index: int) -> str:
    return f"{_SIREN_OFFSET + index:09d}"


@contextmanager
def _capture_selects(engine: AsyncEngine) -> Iterator[list[str]]:
    """Record the ``SELECT`` statements executed while the context is active."""
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        normalized = " ".join(statement.split())
        if normalized.startswith("SELECT"):
            statements.append(normalized)

    event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _record)


def _standalone_op_lookups(statements: list[str]) -> list[str]:
    """Queries whose only purpose is loading OPs by ids (the N+1 pattern)."""
    return [s for s in statements if s.startswith("SELECT organisme_public")]


async def _add_roles(
    session: AsyncSession,
    user: User,
    nb_roles: int,
    *,
    first_index: int = 0,
    role: RoleEnum = RoleEnum.editor,
) -> None:
    """Give ``user`` one role per newly created OP (bulk, single commit)."""
    for index in range(first_index, first_index + nb_roles):
        op_id = _op_id(index)
        session.add(
            OrganismePublic(id=op_id, nom=f"OP {op_id}", type_op=TypeOpEnum.commune)
        )
        session.add(UserRole(user_id=user.id, op_id=op_id, role=role))
    await session.commit()


async def _create_user(session: AsyncSession, slug: str, **kwargs) -> User:
    return await UserFactory.create(
        session=session,
        email=f"nplusone-{slug}@test.fr",
        is_active=True,
        is_pending=False,
        **kwargs,
    )


@pytest.fixture
async def admin_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Authenticated client whose user holds the global ipper_admin role."""
    integration_db_session.add(
        UserRole(user_id=user_token["user"].id, role=RoleEnum.ipper_admin, op_id=None)
    )
    await integration_db_session.commit()
    return authenticated_async_client


def _roles_of(items: list[dict], user: User) -> dict:
    """Roles of ``user`` in a /users payload."""
    item = next(item for item in items if item["id"] == str(user.id))
    return item["roles"]


class TestListUsersOpDetailLoading:
    @pytest.mark.asyncio
    async def test_list_users_loads_op_details_without_dedicated_lookup(
        self,
        admin_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
    ):
        """
        GIVEN a user holding roles on more OPs than the selectin chunk size
        WHEN GET /users lists that user
        THEN no dedicated ``organisme_public ... WHERE id IN (...)`` lookup is
             issued (the OP detail is joined to the roles query), and opDetail
             is still filled for every returned role.
        """
        user = await _create_user(integration_db_session, "opdetail")
        await _add_roles(integration_db_session, user, MANY_ROLES)

        with _capture_selects(integration_engine) as statements:
            response = await admin_async_client.get(USERS_URL, params={"pageSize": 10})

        assert response.status_code == 200, response.text
        assert _standalone_op_lookups(statements) == []
        # The OP detail comes from the roles query itself.
        assert any(
            "FROM user_op_role" in s and "JOIN organisme_public" in s
            for s in statements
        ), statements

        roles = _roles_of(response.json()["items"], user)
        assert len(roles) == MANY_ROLES
        first_role = roles[_op_id(0)]
        assert first_role["role"] == RoleEnum.editor.value
        assert first_role["opDetail"] == {
            "nom": f"OP {_op_id(0)}",
            "typeOp": TypeOpEnum.commune.value,
        }

    @pytest.mark.asyncio
    async def test_list_users_query_count_does_not_grow_with_roles(
        self,
        admin_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
    ):
        """
        GIVEN a user with a handful of roles
        WHEN GET /users is called again after that same user gained hundreds of
             roles on distinct OPs
        THEN the number of statements is unchanged: the listing never issues one
             OP query per chunk of role ids (N+1).
        """
        user = await _create_user(integration_db_session, "grow")
        await _add_roles(integration_db_session, user, 2)

        # The integration client shares a single session across requests
        # (production gets one session per request): expire the loaded state so
        # the second listing really re-reads the roles instead of reusing the
        # collections already present in the identity map.
        integration_db_session.expire_all()

        with _capture_selects(integration_engine) as before:
            response = await admin_async_client.get(USERS_URL, params={"pageSize": 10})
        assert response.status_code == 200, response.text

        await _add_roles(integration_db_session, user, MANY_ROLES, first_index=2)
        integration_db_session.expire_all()

        with _capture_selects(integration_engine) as after:
            response = await admin_async_client.get(USERS_URL, params={"pageSize": 10})
        assert response.status_code == 200, response.text
        assert len(_roles_of(response.json()["items"], user)) == MANY_ROLES + 2

        assert len(after) == len(before), (before, after)


class TestGetMyProfileOpDetailLoading:
    @pytest.mark.asyncio
    async def test_get_my_profile_loads_op_details_without_dedicated_lookup(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        integration_engine: AsyncEngine,
        user_token: dict,
    ):
        """
        GIVEN the authenticated user holds roles on more OPs than the selectin
             chunk size
        WHEN GET /users/me returns the profile (and its roles)
        THEN no dedicated ``organisme_public ... WHERE id IN (...)`` lookup is
             issued by the auth dependency / role loading, and the roles are
             still returned with their opDetail.
        """
        user = user_token["user"]
        await _add_roles(integration_db_session, user, MANY_ROLES)

        with _capture_selects(integration_engine) as statements:
            response = await authenticated_async_client.get(build_api_url("users/me"))

        assert response.status_code == 200, response.text
        assert _standalone_op_lookups(statements) == []

        roles = response.json()["roles"]
        assert len(roles) == MANY_ROLES
        assert roles[_op_id(0)]["opDetail"] == {
            "nom": f"OP {_op_id(0)}",
            "typeOp": TypeOpEnum.commune.value,
        }
