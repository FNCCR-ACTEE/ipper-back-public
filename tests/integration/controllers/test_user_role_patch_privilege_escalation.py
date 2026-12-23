"""Integration tests for PATCH /user-roles — role/OP coherence guard.

Regression tests for a privilege escalation (security assessment F2):

    PATCH /api/v1/user-roles?userId=<self-or-accomplice>&opId=<an-OP-you-administer>
    Authorization: Bearer <OP admin token>
    {"role": "ipper_admin"}

``update_user_role`` did not validate the (role, opId) coherence, so an
OP-scoped admin could store a *global* role on an OP-scoped row. The
permission engine keys global roles on the role name, so the row was then
seen as ``"global"`` and granted platform-wide administration access.

The inverse direction is also covered: an OP-scoped role stored with a NULL
op_id is matched by the permission engine in global contexts.
"""

from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_cryptography_settings
from app.db.database_util import async_insert_and_commit
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_role import UserRole
from app.utils.jwt import create_access_token

from tests.utils import build_api_url


USER_ROLES_URL = "user-roles"
ADMIN_TASK_RUNS_URL = "admin/task-runs"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def op(integration_db_session: AsyncSession) -> OrganismePublic:
    """OP administered by the attacker (write on gestion_equipe)."""
    op = OrganismePublic(id="400000001", nom="Attacker OP", type_op=TypeOpEnum.commune)
    return await async_insert_and_commit(integration_db_session, op)


@pytest.fixture
async def op_admin_role(
    user_token: dict, integration_db_session: AsyncSession, op: OrganismePublic
) -> UserRole:
    """Make the authenticated user a plain OP admin (no global role)."""
    role = UserRole(
        user_id=user_token["user"].id,
        op_id=op.id,
        role=RoleEnum.admin,
        is_inherited=False,
    )
    integration_db_session.add(role)
    await integration_db_session.commit()
    return role


@pytest.fixture
async def target_user(
    integration_db_session: AsyncSession, op: OrganismePublic
) -> User:
    """User whose role the attacker tries to escalate (free userId param).

    The row already exists on the attacker's OP (as after a legitimate
    ``POST /user-roles``): PATCH only updates existing rows.
    """
    user = User(
        id=uuid4(),
        email="accomplice@example.com",
        is_active=True,
        is_pending=False,
        prenom="Accomplice",
        nom="User",
    )
    integration_db_session.add(user)
    integration_db_session.add(
        UserRole(
            user_id=user.id,
            op_id=op.id,
            role=RoleEnum.reader,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()
    return user


@pytest.fixture
async def target_client(
    integration_app, target_user: User, async_integration_client: AsyncClient
):
    """Client authenticated as the target user (real JWT, DB-loaded roles)."""
    token = create_access_token(target_user, get_cryptography_settings())
    async with AsyncClient(
        transport=ASGITransport(app=integration_app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client


@pytest.fixture
async def global_editor_client(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
) -> AsyncClient:
    """Authenticated user promoted to the global ``ipper_editor`` role."""
    await _add_global_role(
        integration_db_session, user_token["user"].id, RoleEnum.ipper_editor
    )
    return authenticated_async_client


@pytest.fixture
async def global_admin_client(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
) -> AsyncClient:
    """Authenticated user promoted to the global ``ipper_admin`` role."""
    await _add_global_role(
        integration_db_session, user_token["user"].id, RoleEnum.ipper_admin
    )
    return authenticated_async_client


async def _get_raw_role_rows(db: AsyncSession, user_id) -> list[tuple[str, str | None]]:
    """Read (role, op_id) straight from the DB, bypassing the ORM identity map."""
    result = await db.execute(
        select(UserRole.role, UserRole.op_id).where(UserRole.user_id == user_id)
    )
    return [(row.role, row.op_id) for row in result.all()]


async def _add_global_role(db: AsyncSession, user_id, role: RoleEnum) -> None:
    """Give a user a global role (op_id IS NULL) and commit."""
    db.add(UserRole(user_id=user_id, op_id=None, role=role, is_inherited=False))
    await db.commit()


# The DB guard is what normally makes incoherent rows impossible. It is
# temporarily dropped to simulate legacy rows created before the fix was
# deployed (i.e. before the migration ran). The DROP executes inside the test
# transaction, which is rolled back at teardown — so the constraint (and the
# schema) is restored without any cleanup, and a row inserted there never
# leaks into another test.
async def _allow_incoherent_rows(db: AsyncSession) -> None:
    await db.execute(
        text("ALTER TABLE user_op_role DROP CONSTRAINT ck_user_op_role_global_no_op")
    )
    await db.commit()


async def _create_user_with_global_role(
    db: AsyncSession, email: str, role: RoleEnum
) -> User:
    """Insert an active user holding the given global role."""
    user = User(
        id=uuid4(),
        email=email,
        is_active=True,
        is_pending=False,
        prenom="Target",
        nom="User",
    )
    db.add(user)
    db.add(UserRole(user_id=user.id, op_id=None, role=role, is_inherited=False))
    await db.commit()
    return user


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_user_role_cannot_store_global_role_on_op_row(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    op_admin_role: UserRole,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN an OP admin (write on gestion_equipe for one OP)
    WHEN PATCH stores a global role (ipper_admin) on that OP's row
    THEN the request is rejected (422) and the row is left untouched
    """
    response = await authenticated_async_client.patch(
        build_api_url(f"{USER_ROLES_URL}?userId={target_user.id}&opId={op.id}"),
        json={"role": "ipper_admin"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["name"] == "GlobalRoleWithOpIdError"
    assert "ipper_admin" in body["message"]

    rows = await _get_raw_role_rows(integration_db_session, target_user.id)
    assert rows == [("reader", op.id)]


@pytest.mark.asyncio
async def test_patch_user_role_global_role_on_op_row_grants_no_global_access(
    authenticated_async_client: AsyncClient,
    target_client: AsyncClient,
    op_admin_role: UserRole,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN an OP admin escalating an accomplice to ipper_admin through PATCH
    WHEN the accomplice then calls a global-administration-only endpoint
    THEN access is denied (403) — no platform-wide privilege was granted
    """
    patch_response = await authenticated_async_client.patch(
        build_api_url(f"{USER_ROLES_URL}?userId={target_user.id}&opId={op.id}"),
        json={"role": "ipper_admin"},
    )
    assert patch_response.status_code == 422

    admin_response = await target_client.get(build_api_url(ADMIN_TASK_RUNS_URL))

    assert admin_response.status_code == 403


@pytest.mark.asyncio
async def test_patch_user_role_cannot_self_escalate_to_global_role(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    op_admin_role: UserRole,
    user_token: dict,
    op: OrganismePublic,
):
    """GIVEN an OP admin patching one of their own rows
    WHEN they try to store a global role on it (userId=<self>)
    THEN the request is rejected (422) and their row keeps the OP-scoped role
    """
    response = await authenticated_async_client.patch(
        build_api_url(f"{USER_ROLES_URL}?userId={user_token['user'].id}&opId={op.id}"),
        json={"role": "ipper_admin"},
    )

    assert response.status_code == 422

    rows = await _get_raw_role_rows(integration_db_session, user_token["user"].id)
    assert rows == [("admin", op.id)]


@pytest.mark.asyncio
async def test_patch_user_role_cascade_cannot_spread_global_role_to_descendants(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    op_admin_role: UserRole,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN the default cascadeToDescendants=true
    WHEN PATCH tries to store a global role on an OP row
    THEN it is rejected before any descendant row is touched (422)
    """
    response = await authenticated_async_client.patch(
        build_api_url(
            f"{USER_ROLES_URL}?userId={target_user.id}&opId={op.id}"
            "&cascadeToDescendants=true"
        ),
        json={"role": "ipper_admin"},
    )

    assert response.status_code == 422

    rows = await _get_raw_role_rows(integration_db_session, target_user.id)
    assert rows == [("reader", op.id)]


@pytest.mark.asyncio
async def test_patch_op_role_cannot_be_stored_without_op_id(
    global_editor_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN a global role holder (the only one reaching the global branch)
    WHEN PATCH stores an OP-scoped role (admin) on a global row (no opId)
    THEN the request is rejected (422) — such an OP role stored with a NULL
         op_id would be matched by the permission engine in global contexts
    """
    target = await _create_user_with_global_role(
        integration_db_session, "op-role-target@example.com", RoleEnum.ipper_admin
    )

    response = await global_editor_client.patch(
        build_api_url(f"{USER_ROLES_URL}?userId={target.id}"),
        json={"role": "admin"},
    )

    assert response.status_code == 422

    rows = await _get_raw_role_rows(integration_db_session, target.id)
    assert rows == [("ipper_admin", None)]


@pytest.mark.asyncio
async def test_patch_global_role_still_updates_global_row(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN a global role holder
    WHEN PATCH updates a global row (no opId) with a global role
    THEN the update still works (200) — the legitimate path is preserved
    """
    target = await _create_user_with_global_role(
        integration_db_session, "global-target@example.com", RoleEnum.ipper_editor
    )

    response = await global_admin_client.patch(
        build_api_url(f"{USER_ROLES_URL}?userId={target.id}"),
        json={"role": "ipper_admin"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == "ipper_admin"
    assert response.json()["opId"] is None

    rows = await _get_raw_role_rows(integration_db_session, target.id)
    assert rows == [("ipper_admin", None)]


@pytest.mark.asyncio
async def test_db_constraint_rejects_global_role_on_op_row(
    integration_db_session: AsyncSession,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN the DB-level guard (ck_user_op_role_global_no_op)
    WHEN an incoherent (global role, opId) row is inserted directly
    THEN the database rejects it (IntegrityError)
    """
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op.id,
            role=RoleEnum.ipper_admin,
            is_inherited=False,
        )
    )

    with pytest.raises(IntegrityError):
        await integration_db_session.commit()

    await integration_db_session.rollback()


@pytest.mark.asyncio
async def test_db_constraint_rejects_op_role_without_op_id(
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN the DB-level guard (ck_user_op_role_global_no_op)
    WHEN an incoherent (OP role, op_id NULL) row is inserted directly
    THEN the database rejects it (IntegrityError)
    """
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=None,
            role=RoleEnum.admin,
            is_inherited=False,
        )
    )

    with pytest.raises(IntegrityError):
        await integration_db_session.commit()

    await integration_db_session.rollback()


@pytest.mark.asyncio
async def test_legacy_global_role_on_op_row_grants_no_global_access(
    target_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN a row created *before* the fix was deployed (the migration has not
         been applied yet, so the DB constraint is dropped to simulate it)
    WHEN the permission engine loads this user's roles
    THEN the row stays scoped to its OP: no "global" key, no admin access
    """
    await _allow_incoherent_rows(integration_db_session)
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op.id,
            role=RoleEnum.ipper_admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()

    # The row really is stored (the test is not vacuous)
    assert ("ipper_admin", op.id) in await _get_raw_role_rows(
        integration_db_session, target_user.id
    )

    permissions_response = await target_client.get(
        build_api_url("user-permissions/mine")
    )
    assert permissions_response.status_code == 200
    permissions = permissions_response.json()["permissions"]
    assert "global" not in permissions
    # Kept, but scoped to its OP (never platform-wide)
    assert op.id in permissions

    admin_response = await target_client.get(build_api_url(ADMIN_TASK_RUNS_URL))
    assert admin_response.status_code == 403


@pytest.mark.asyncio
async def test_legacy_op_role_without_op_id_is_ignored(
    target_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN a legacy row (OP role, op_id NULL) that the permission engine would
         match in the global context through a NULL key
    WHEN the permission engine loads this user's roles
    THEN the row is ignored (no NULL/"global" key, no admin access)
    """
    await _allow_incoherent_rows(integration_db_session)
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=None,
            role=RoleEnum.admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()

    assert ("admin", None) in await _get_raw_role_rows(
        integration_db_session, target_user.id
    )

    permissions_response = await target_client.get(
        build_api_url("user-permissions/mine")
    )
    assert permissions_response.status_code == 200
    permissions = permissions_response.json()["permissions"]
    # A NULL key would match every "global" permission check
    assert "global" not in permissions
    assert "None" not in permissions

    admin_response = await target_client.get(build_api_url(ADMIN_TASK_RUNS_URL))
    assert admin_response.status_code == 403


@pytest.mark.asyncio
async def test_patch_op_role_on_own_op_still_works(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    op_admin_role: UserRole,
    target_user: User,
    op: OrganismePublic,
):
    """GIVEN an OP admin
    WHEN PATCH applies a coherent OP-scoped role on that OP
    THEN the update works (200) — legitimate role management is preserved
    """
    response = await authenticated_async_client.patch(
        build_api_url(
            f"{USER_ROLES_URL}?userId={target_user.id}&opId={op.id}"
            "&cascadeToDescendants=false"
        ),
        json={"role": "editor"},
    )

    assert response.status_code == 200
    assert response.json()["role"] == "editor"
    assert response.json()["opId"] == op.id

    rows = await _get_raw_role_rows(integration_db_session, target_user.id)
    assert rows == [("editor", op.id)]
