"""Integration tests for PUT /user-roles?userId= — declarative role sync."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_UPDATE, ENTITY_USER_ROLE
from app.core.settings import get_audit_settings
from app.db.database_util import async_insert_and_commit
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.audit.activity import AuditActivity
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.models.user import User
from app.models.user_role import UserRole

from tests.utils import build_api_url


BASE_URL = "user-roles"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Promote the already-authenticated user to ipper_admin global role."""
    admin_role = UserRole(
        user_id=user_token["user"].id,
        role=RoleEnum.ipper_admin,
        op_id=None,
    )
    integration_db_session.add(admin_role)
    await integration_db_session.commit()
    return authenticated_async_client


@pytest.fixture
async def scoped_op(integration_db_session: AsyncSession) -> OrganismePublic:
    """OP administered by the (non-global) authenticated user."""
    op = OrganismePublic(id="400000010", nom="Scoped OP", type_op=TypeOpEnum.cc)
    return await async_insert_and_commit(integration_db_session, op)


@pytest.fixture
async def scoped_sibling_op(integration_db_session: AsyncSession) -> OrganismePublic:
    """Second OP administered by the (non-global) authenticated user."""
    op = OrganismePublic(id="400000011", nom="Scoped Sibling OP", type_op=TypeOpEnum.cc)
    return await async_insert_and_commit(integration_db_session, op)


@pytest.fixture
async def foreign_op(integration_db_session: AsyncSession) -> OrganismePublic:
    """OP NOT administered by the authenticated user."""
    op = OrganismePublic(id="400000020", nom="Foreign OP", type_op=TypeOpEnum.cc)
    return await async_insert_and_commit(integration_db_session, op)


@pytest.fixture
async def op_admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    scoped_op: OrganismePublic,
    scoped_sibling_op: OrganismePublic,
) -> AsyncClient:
    """Give the authenticated user an OP-scoped admin role (Tier 2 caller).

    ``admin`` is the only OP-scoped role holding delete on gestion_equipe.
    """
    for op in (scoped_op, scoped_sibling_op):
        integration_db_session.add(
            UserRole(
                user_id=user_token["user"].id,
                op_id=op.id,
                role=RoleEnum.admin,
                is_inherited=False,
            )
        )
    await integration_db_session.commit()
    return authenticated_async_client


@pytest.fixture
async def target_user(integration_db_session: AsyncSession) -> User:
    """Create a separate user whose roles we will sync."""
    user = User(
        id=uuid4(),
        email="target@example.com",
        is_active=True,
        is_pending=False,
        prenom="Target",
        nom="User",
    )
    return await async_insert_and_commit(integration_db_session, user)


@pytest.fixture
async def op_hierarchy(integration_db_session: AsyncSession):
    """Create a 3-level OP hierarchy: parent → child → grandchild."""
    parent = OrganismePublic(id="400000001", nom="Sync Parent", type_op=TypeOpEnum.cc)
    child = OrganismePublic(
        id="400000002", nom="Sync Child", type_op=TypeOpEnum.commune
    )
    grandchild = OrganismePublic(
        id="400000003", nom="Sync Grandchild", type_op=TypeOpEnum.commune
    )
    await async_insert_and_commit(integration_db_session, parent)
    await async_insert_and_commit(integration_db_session, child)
    await async_insert_and_commit(integration_db_session, grandchild)

    integration_db_session.add(
        OrganismePublicParent(parent_id=parent.id, child_id=child.id)
    )
    integration_db_session.add(
        OrganismePublicParent(parent_id=child.id, child_id=grandchild.id)
    )
    await integration_db_session.commit()

    return {"parent": parent, "child": child, "grandchild": grandchild}


async def _get_all_roles(db: AsyncSession, user_id) -> list[UserRole]:
    """Fetch all roles for a user from DB."""
    result = await db.execute(select(UserRole).where(UserRole.user_id == user_id))
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_create_from_scratch(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN a user with no roles and an OP
    WHEN PUT with one OP role (no cascade)
    THEN role is created, response has inserted=1
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {
                    "opId": op_hierarchy["parent"].id,
                    "role": "admin",
                    "cascadeToDescendants": False,
                }
            ]
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["inserted"] == 1
    assert data["updated"] == 0
    assert data["deleted"] == 0
    assert data["total"] == 1
    assert op_hierarchy["parent"].id in data["roles"]

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 1
    assert db_roles[0].op_id == op_hierarchy["parent"].id
    assert db_roles[0].role == RoleEnum.admin


@pytest.mark.asyncio
async def test_sync_delete_all_on_empty_payload(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN a user with existing roles
    WHEN PUT with empty roles list
    THEN all roles are deleted
    """
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.admin,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": []},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["deleted"] == 1
    assert data["total"] == 0

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 0


@pytest.mark.asyncio
async def test_sync_global_admin_replaces_complete_state(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN a target user holding a global role and roles on several OPs
    WHEN a global admin PUTs a payload listing only one of them
    THEN every other role is deleted (unrestricted full replacement)
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=None, role=RoleEnum.ipper_admin)
    )
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op_hierarchy["grandchild"].id,
            role=RoleEnum.admin,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {
                    "opId": op_hierarchy["parent"].id,
                    "role": "reader",
                    "cascadeToDescendants": False,
                }
            ]
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["updated"] == 1
    assert data["deleted"] == 2

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 1
    assert db_roles[0].op_id == op_hierarchy["parent"].id
    assert db_roles[0].role == RoleEnum.reader


@pytest.mark.asyncio
async def test_sync_idempotent(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN a user with a role matching the desired state
    WHEN PUT the same state
    THEN no changes (inserted=0, updated=0, deleted=0)
    """
    integration_db_session.add(
        UserRole(
            user_id=target_user.id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {
                    "opId": op_hierarchy["parent"].id,
                    "role": "admin",
                    "cascadeToDescendants": False,
                }
            ]
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["inserted"] == 0
    assert data["updated"] == 0
    assert data["deleted"] == 0
    assert data["unchanged"] == 1


@pytest.mark.asyncio
async def test_sync_cascade_creates_inherited_roles(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN a 3-level OP hierarchy
    WHEN PUT with cascade=true on parent
    THEN child and grandchild get inherited roles
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {
                    "opId": op_hierarchy["parent"].id,
                    "role": "editor",
                    "cascadeToDescendants": True,
                }
            ]
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["inserted"] == 3
    assert data["total"] == 3

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    roles_by_op = {r.op_id: r for r in db_roles}

    assert roles_by_op[op_hierarchy["parent"].id].role == RoleEnum.editor
    assert roles_by_op[op_hierarchy["parent"].id].is_inherited is False
    assert roles_by_op[op_hierarchy["child"].id].role == RoleEnum.editor
    assert roles_by_op[op_hierarchy["child"].id].is_inherited is True
    assert roles_by_op[op_hierarchy["grandchild"].id].role == RoleEnum.editor
    assert roles_by_op[op_hierarchy["grandchild"].id].is_inherited is True


@pytest.mark.asyncio
async def test_sync_explicit_cuts_cascade_chain(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN parent(admin, cascade=true) + child(editor, cascade=true)
    WHEN PUT is called
    THEN child is explicit (editor), grandchild inherits from child (editor, not admin)
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {"opId": op_hierarchy["parent"].id, "role": "admin"},
                {"opId": op_hierarchy["child"].id, "role": "editor"},
            ]
        },
    )

    assert response.status_code == 200

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    roles_by_op = {r.op_id: r for r in db_roles}

    assert roles_by_op[op_hierarchy["parent"].id].role == RoleEnum.admin
    assert roles_by_op[op_hierarchy["parent"].id].is_inherited is False
    assert roles_by_op[op_hierarchy["child"].id].role == RoleEnum.editor
    assert roles_by_op[op_hierarchy["child"].id].is_inherited is False
    assert roles_by_op[op_hierarchy["grandchild"].id].role == RoleEnum.editor
    assert roles_by_op[op_hierarchy["grandchild"].id].is_inherited is True


@pytest.mark.asyncio
async def test_sync_no_cascade_skips_descendants(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
):
    """GIVEN cascade=false on parent
    WHEN PUT is called
    THEN only parent gets the role, no descendants
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {
                    "opId": op_hierarchy["parent"].id,
                    "role": "admin",
                    "cascadeToDescendants": False,
                }
            ]
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["inserted"] == 1
    assert data["updated"] == 0
    assert data["deleted"] == 0
    assert data["total"] == 1

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    roles_by_op = {r.op_id: r for r in db_roles}

    assert roles_by_op[op_hierarchy["parent"].id].role == RoleEnum.admin
    assert roles_by_op[op_hierarchy["parent"].id].is_inherited is False
    assert op_hierarchy["child"].id not in roles_by_op
    assert op_hierarchy["grandchild"].id not in roles_by_op


@pytest.mark.asyncio
async def test_sync_nonexistent_user_404(
    admin_authenticated_async_client: AsyncClient,
):
    """GIVEN a random UUID
    WHEN PUT roles for that user
    THEN 404
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={uuid4()}"),
        json={"roles": []},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_sync_nonexistent_op_404(
    admin_authenticated_async_client: AsyncClient,
    target_user: User,
):
    """GIVEN an invalid SIREN in payload
    WHEN PUT is called
    THEN 404
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": "999999999", "role": "admin"}]},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_sync_invalid_payload_global_role_with_op(
    admin_authenticated_async_client: AsyncClient,
    target_user: User,
):
    """GIVEN a global role with an opId
    WHEN PUT is called
    THEN 422 validation error
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": "219400801", "role": "ipper_admin"}]},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_sync_invalid_payload_op_role_without_op(
    admin_authenticated_async_client: AsyncClient,
    target_user: User,
):
    """GIVEN an OP-scoped role without opId
    WHEN PUT is called
    THEN 422 validation error
    """
    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"role": "admin"}]},
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Authorization (Tier 2 — OP-scoped callers)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_empty_payload_requires_authorization(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN an authenticated user holding no role at all
    WHEN PUT is called with an empty roles list
    THEN 403 and the target roles are left untouched
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=None, role=RoleEnum.ipper_admin)
    )
    await integration_db_session.commit()

    response = await authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": []},
    )

    assert response.status_code == 403

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 1
    assert db_roles[0].role == RoleEnum.ipper_admin
    assert db_roles[0].op_id is None


@pytest.mark.asyncio
async def test_sync_op_admin_empty_payload_requires_authorization(
    op_admin_authenticated_async_client: AsyncClient,
    scoped_op: OrganismePublic,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN an OP admin (delete permission on gestion_equipe for one OP)
    WHEN PUT is called with an empty roles list
    THEN 403 — wiping every role of a user is reserved to global admins
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=scoped_op.id, role=RoleEnum.editor)
    )
    await integration_db_session.commit()

    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": []},
    )

    assert response.status_code == 403

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 1
    assert db_roles[0].op_id == scoped_op.id


@pytest.mark.asyncio
async def test_sync_op_admin_preserves_global_role(
    op_admin_authenticated_async_client: AsyncClient,
    scoped_op: OrganismePublic,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN a target user holding a global ipper_admin role
    WHEN an OP admin syncs a payload that does not list this global role
    THEN the global role is preserved
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=None, role=RoleEnum.ipper_admin)
    )
    await integration_db_session.commit()

    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": scoped_op.id, "role": "admin"}]},
    )

    assert response.status_code == 200
    assert response.json()["inserted"] == 1

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    global_roles = [r for r in db_roles if r.op_id is None]
    assert len(global_roles) == 1
    assert global_roles[0].role == RoleEnum.ipper_admin


@pytest.mark.asyncio
async def test_sync_op_admin_preserves_roles_of_other_ops(
    op_admin_authenticated_async_client: AsyncClient,
    scoped_op: OrganismePublic,
    foreign_op: OrganismePublic,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN a target user holding a role on an OP the caller does not administer
    WHEN an OP admin syncs a payload covering only its own OP
    THEN the foreign OP role is preserved
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=foreign_op.id, role=RoleEnum.admin)
    )
    await integration_db_session.commit()

    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": scoped_op.id, "role": "editor"}]},
    )

    assert response.status_code == 200

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    roles_by_op = {r.op_id: r for r in db_roles}
    assert set(roles_by_op) == {scoped_op.id, foreign_op.id}
    assert roles_by_op[foreign_op.id].role == RoleEnum.admin
    assert roles_by_op[scoped_op.id].role == RoleEnum.editor


@pytest.mark.asyncio
async def test_sync_op_admin_deletes_role_inside_its_scope_only(
    op_admin_authenticated_async_client: AsyncClient,
    scoped_op: OrganismePublic,
    scoped_sibling_op: OrganismePublic,
    foreign_op: OrganismePublic,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN a target user with roles on two administered OPs, a foreign OP and a global role
    WHEN an OP admin syncs a payload covering only one of its OPs
    THEN the missing in-scope role is deleted, the out-of-scope ones are preserved
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=scoped_op.id, role=RoleEnum.editor)
    )
    integration_db_session.add(
        UserRole(
            user_id=target_user.id, op_id=scoped_sibling_op.id, role=RoleEnum.reader
        )
    )
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=foreign_op.id, role=RoleEnum.admin)
    )
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=None, role=RoleEnum.ipper_admin)
    )
    await integration_db_session.commit()

    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": scoped_sibling_op.id, "role": "reader"}]},
    )

    assert response.status_code == 200
    assert response.json()["deleted"] == 1
    assert response.json()["updated"] == 0

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    roles_by_op = {r.op_id: r for r in db_roles}
    # In-scope deletion applied (declarative sync still holds in scope)
    assert scoped_op.id not in roles_by_op
    # Out-of-scope roles preserved
    assert roles_by_op[scoped_sibling_op.id].role == RoleEnum.reader
    assert roles_by_op[foreign_op.id].role == RoleEnum.admin
    assert roles_by_op[None].role == RoleEnum.ipper_admin


@pytest.mark.asyncio
async def test_sync_op_admin_cannot_assign_global_role(
    op_admin_authenticated_async_client: AsyncClient,
    target_user: User,
):
    """GIVEN an OP admin
    WHEN PUT tries to assign a global role
    THEN 422 validation error
    """
    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"role": "ipper_admin"}]},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_sync_op_admin_cannot_target_foreign_op(
    op_admin_authenticated_async_client: AsyncClient,
    foreign_op: OrganismePublic,
    integration_db_session: AsyncSession,
    target_user: User,
):
    """GIVEN an OP admin and an OP it does not administer
    WHEN PUT targets that foreign OP
    THEN 422 and no role is touched
    """
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=foreign_op.id, role=RoleEnum.admin)
    )
    await integration_db_session.commit()

    response = await op_admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={"roles": [{"opId": foreign_op.id, "role": "reader"}]},
    )

    assert response.status_code == 422

    db_roles = await _get_all_roles(integration_db_session, target_user.id)
    assert len(db_roles) == 1
    assert db_roles[0].role == RoleEnum.admin


@pytest.mark.asyncio
async def test_sync_audits_the_change_of_an_existing_direct_role(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    target_user: User,
    op_hierarchy: dict,
    monkeypatch,
):
    """GIVEN the activity audit enabled and a target user holding a direct
    reader role on an OP
    WHEN a sync PUT turns that role into editor
    THEN one UPDATE event on the user's role is written with the values before
    and after the sync (the bulk UPDATE of the sync rewrites the loaded
    instances, so the old values must come from a snapshot)
    """

    @asynccontextmanager
    async def _session_factory():
        yield integration_db_session

    real_settings = get_audit_settings()
    monkeypatch.setattr(
        "app.services.audit.helper.db",
        SimpleNamespace(session_factory=_session_factory),
    )
    monkeypatch.setattr(
        "app.services.audit.helper.get_audit_settings",
        lambda: real_settings.model_copy(update={"activity_logs": True}),
    )
    parent_id = op_hierarchy["parent"].id
    integration_db_session.add(
        UserRole(user_id=target_user.id, op_id=parent_id, role=RoleEnum.reader)
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.put(
        build_api_url(f"{BASE_URL}?userId={target_user.id}"),
        json={
            "roles": [
                {"opId": parent_id, "role": "editor", "cascadeToDescendants": False}
            ]
        },
    )

    assert response.status_code == 200
    assert response.json()["updated"] == 1
    events = (
        (
            await integration_db_session.execute(
                select(AuditActivity).where(
                    AuditActivity.entity_type == ENTITY_USER_ROLE,
                    AuditActivity.entity_id == target_user.id,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    event = events[0]
    assert event.action == ACTION_UPDATE
    assert event.op_id == parent_id
    assert event.op_name == op_hierarchy["parent"].nom
    assert event.old_values == {
        "role": "reader",
        "op_id": parent_id,
        "is_inherited": False,
    }
    assert event.new_values == {
        "role": "editor",
        "op_id": parent_id,
        "is_inherited": False,
    }
