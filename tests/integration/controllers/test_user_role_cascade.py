"""Integration tests for user-role cascade behavior (cascadeToDescendants)."""

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.factory.user import UserFactory
from tests.utils import build_api_url


BASE_URL = "user-roles"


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


async def _get_user_roles(db: AsyncSession, user_id, op_id: str) -> UserRole | None:
    """Helper to fetch a specific user role from DB."""
    result = await db.execute(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.op_id == op_id)
    )
    return result.scalar_one_or_none()


async def _count_user_roles(db: AsyncSession, user_id, op_id: str) -> int:
    """Helper to count user-role rows for a given (user, op) pair.

    Used instead of scalar_one_or_none() to detect duplicate inserts, which
    would otherwise surface as MultipleResultsFound rather than a clear count.
    """
    result = await db.execute(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.op_id == op_id)
    )
    return len(list(result.scalars().all()))


# --- POST cascade tests ---


@pytest.mark.asyncio
async def test_post_with_cascade_creates_inherited_roles(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN an OP hierarchy parent → child → grandchild
    WHEN POST /user-roles with cascadeToDescendants=true and role=editor on parent
    THEN user has editor on parent (inherited=false), child and grandchild (inherited=true)
    """
    user_id = str(user_token["user"].id)

    response = await admin_authenticated_async_client.post(
        build_api_url(BASE_URL),
        params={"userId": user_id, "cascadeToDescendants": "true"},
        json={"opId": op_hierarchy["parent"].id, "role": "editor"},
    )
    assert response.status_code == 201, response.text

    parent_role = await _get_user_roles(
        integration_db_session, user_token["user"].id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_token["user"].id, op_hierarchy["child"].id
    )
    grandchild_role = await _get_user_roles(
        integration_db_session, user_token["user"].id, op_hierarchy["grandchild"].id
    )

    assert parent_role is not None
    assert parent_role.role == RoleEnum.editor
    assert parent_role.is_inherited is False

    assert child_role is not None
    assert child_role.role == RoleEnum.editor
    assert child_role.is_inherited is True

    assert grandchild_role is not None
    assert grandchild_role.role == RoleEnum.editor
    assert grandchild_role.is_inherited is True


@pytest.mark.asyncio
async def test_post_with_cascade_diamond_dag_no_duplicate(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    diamond_op_hierarchy: dict,
):
    """
    GIVEN a diamond-shaped OP DAG (P → A, P → B, A → D, B → D) where the
          grandchild D is reachable via two distinct paths
    WHEN POST /user-roles with cascadeToDescendants=true and role=reader on P
    THEN the request succeeds (201, not a 500 IntegrityError) and D has
         exactly ONE inherited role row (not one per path)
    """
    user_id = str(user_token["user"].id)

    response = await admin_authenticated_async_client.post(
        build_api_url(BASE_URL),
        params={"userId": user_id, "cascadeToDescendants": "true"},
        json={"opId": diamond_op_hierarchy["parent"].id, "role": "reader"},
    )
    assert response.status_code == 201, response.text

    grandchild_count = await _count_user_roles(
        integration_db_session,
        user_token["user"].id,
        diamond_op_hierarchy["grandchild"].id,
    )
    assert grandchild_count == 1

    grandchild_role = await _get_user_roles(
        integration_db_session,
        user_token["user"].id,
        diamond_op_hierarchy["grandchild"].id,
    )
    assert grandchild_role is not None
    assert grandchild_role.role == RoleEnum.reader
    assert grandchild_role.is_inherited is True

    # The intermediate children are inherited too
    for key in ("child_a", "child_b"):
        role = await _get_user_roles(
            integration_db_session, user_token["user"].id, diamond_op_hierarchy[key].id
        )
        assert role is not None
        assert role.role == RoleEnum.reader
        assert role.is_inherited is True


@pytest.mark.asyncio
async def test_post_with_cascade_preserves_explicit_roles(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN an OP hierarchy parent → child, user already has explicit admin role on child
    WHEN POST /user-roles with cascadeToDescendants=true and role=editor on parent
    THEN child keeps its explicit admin role (not overwritten)
    """
    user_id = user_token["user"].id

    # Pre-assign explicit admin role on child
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.post(
        build_api_url(BASE_URL),
        params={"userId": str(user_id), "cascadeToDescendants": "true"},
        json={"opId": op_hierarchy["parent"].id, "role": "editor"},
    )
    assert response.status_code == 201, response.text

    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    assert child_role is not None
    assert child_role.role == RoleEnum.admin
    assert child_role.is_inherited is False


@pytest.mark.asyncio
async def test_post_without_cascade_no_descendants(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN an OP hierarchy parent → child
    WHEN POST /user-roles with cascadeToDescendants=false and role=editor on parent
    THEN only parent has role, child has no role
    """
    user_id = str(user_token["user"].id)

    response = await admin_authenticated_async_client.post(
        build_api_url(BASE_URL),
        params={"userId": user_id, "cascadeToDescendants": "false"},
        json={"opId": op_hierarchy["parent"].id, "role": "editor"},
    )
    assert response.status_code == 201, response.text

    parent_role = await _get_user_roles(
        integration_db_session, user_token["user"].id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_token["user"].id, op_hierarchy["child"].id
    )

    assert parent_role is not None
    assert child_role is None


# --- PATCH cascade tests ---


@pytest.mark.asyncio
async def test_patch_with_cascade_updates_inherited_descendants(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor) + inherited editor on child
    WHEN PATCH with cascadeToDescendants=true, role=admin on parent
    THEN parent and child both updated to admin
    """
    user_id = user_token["user"].id

    # Setup with parent (direct) + child (inherited)
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.patch(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["parent"].id,
            "cascadeToDescendants": "true",
        },
        json={"role": "admin"},
    )
    assert response.status_code == 200, response.text

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )

    assert parent_role.role == RoleEnum.admin
    assert child_role.role == RoleEnum.admin
    assert child_role.is_inherited is True


@pytest.mark.asyncio
async def test_patch_with_cascade_on_mid_level_preserves_parent(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor, inherited=false) → child (editor, inherited=true) → grandchild (editor, inherited=true)
    WHEN PATCH on child with cascadeToDescendants=true, role=admin
    THEN child → admin, grandchild → admin (inherited=true), parent stays editor
    """
    user_id = user_token["user"].id

    for op_key, inherited in [("parent", False), ("child", True), ("grandchild", True)]:
        integration_db_session.add(
            UserRole(
                user_id=user_id,
                op_id=op_hierarchy[op_key].id,
                role=RoleEnum.editor,
                is_inherited=inherited,
            )
        )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.patch(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["child"].id,
            "cascadeToDescendants": "true",
        },
        json={"role": "admin"},
    )
    assert response.status_code == 200, response.text

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    grandchild_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["grandchild"].id
    )

    assert parent_role.role == RoleEnum.editor  # Untouched
    assert child_role.role == RoleEnum.admin
    assert grandchild_role.role == RoleEnum.admin
    assert grandchild_role.is_inherited is True


# --- DELETE cascade tests ---


@pytest.mark.asyncio
async def test_delete_with_cascade_removes_inherited_descendants(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor) + inherited editor on child
    WHEN DELETE with cascadeToDescendants=true
    THEN both parent and child roles removed
    """
    user_id = user_token["user"].id

    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.delete(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["parent"].id,
            "role": "editor",
            "cascadeToDescendants": "true",
        },
    )
    assert response.status_code == 204

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )

    assert parent_role is None
    assert child_role is None


@pytest.mark.asyncio
async def test_delete_without_cascade_only_removes_parent(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor) + inherited editor on child
    WHEN DELETE with cascadeToDescendants=false
    THEN only parent removed, child still has inherited role
    """
    user_id = user_token["user"].id

    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.delete(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["parent"].id,
            "role": "editor",
            "cascadeToDescendants": "false",
        },
    )
    assert response.status_code == 204

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )

    assert parent_role is None
    assert child_role is not None
    assert child_role.is_inherited is True


@pytest.mark.asyncio
async def test_delete_with_cascade_on_mid_level_preserves_parent(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor, inherited=false) → child (editor, inherited=true) → grandchild (editor, inherited=true)
    WHEN DELETE on child with cascadeToDescendants=true
    THEN child and grandchild removed, parent keeps editor
    """
    user_id = user_token["user"].id

    for op_key, inherited in [("parent", False), ("child", True), ("grandchild", True)]:
        integration_db_session.add(
            UserRole(
                user_id=user_id,
                op_id=op_hierarchy[op_key].id,
                role=RoleEnum.editor,
                is_inherited=inherited,
            )
        )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.delete(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["child"].id,
            "role": "editor",
            "cascadeToDescendants": "true",
        },
    )
    assert response.status_code == 204

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    grandchild_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["grandchild"].id
    )

    assert parent_role is not None
    assert parent_role.role == RoleEnum.editor
    assert child_role is None
    assert grandchild_role is None


@pytest.mark.asyncio
async def test_delete_with_cascade_preserves_explicit_roles(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN parent (editor, inherited=false) → child (editor, inherited=true) → grandchild (admin, inherited=false)
    WHEN DELETE on parent with cascadeToDescendants=true
    THEN parent and child removed, grandchild keeps its explicit admin role
    """
    user_id = user_token["user"].id

    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["grandchild"].id,
            role=RoleEnum.admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.delete(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["parent"].id,
            "role": "editor",
            "cascadeToDescendants": "true",
        },
    )
    assert response.status_code == 204

    parent_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["parent"].id
    )
    child_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    grandchild_role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["grandchild"].id
    )

    assert parent_role is None
    assert child_role is None
    assert grandchild_role is not None
    assert grandchild_role.role == RoleEnum.admin
    assert grandchild_role.is_inherited is False


# --- GET /users parentsOnly tests ---


def _roles_for_user(items: list[dict], user_id) -> dict:
    """Find a user's roles dict in a paginated /users response."""
    target = next((u for u in items if u["id"] == str(user_id)), None)
    assert target is not None, "authenticated user not found in /users response"
    return target["roles"]


@pytest.mark.asyncio
async def test_list_users_parents_only_default_excludes_inherited(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN a user with a direct role and an inherited role
    WHEN GET /users without parentsOnly (default true)
    THEN only the direct role is returned for that user
    """
    user_id = user_token["user"].id
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("users"), params={"pageSize": 100}
    )
    assert response.status_code == 200, response.text

    roles = _roles_for_user(response.json()["items"], user_id)
    assert op_hierarchy["parent"].id in roles  # direct role kept
    assert op_hierarchy["child"].id not in roles  # inherited role excluded


@pytest.mark.asyncio
async def test_list_users_parents_only_false_includes_inherited(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN a user with a direct role and an inherited role
    WHEN GET /users with parentsOnly=false
    THEN both the direct and inherited roles are returned for that user
    """
    user_id = user_token["user"].id
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["parent"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("users"),
        params={"pageSize": 100, "parentsOnly": "false"},
    )
    assert response.status_code == 200, response.text

    roles = _roles_for_user(response.json()["items"], user_id)
    assert op_hierarchy["parent"].id in roles  # direct role
    assert op_hierarchy["child"].id in roles  # inherited role included


# --- POST direct role over an existing inherited role ---


@pytest.mark.asyncio
async def test_post_direct_role_promotes_existing_inherited_role(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN a user with an inherited role on an OP
    WHEN POST /user-roles with a direct role (different value) on that same OP,
         cascadeToDescendants=false
    THEN the inherited role is replaced by the requested direct role
         (is_inherited=False), without a 500 nor a 409
    """
    user_id = user_token["user"].id

    # Existing inherited role (e.g. cascaded from a parent)
    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.reader,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.post(
        build_api_url(BASE_URL),
        params={"userId": str(user_id), "cascadeToDescendants": "false"},
        json={"opId": op_hierarchy["child"].id, "role": "editor"},
    )
    assert response.status_code == 201, response.text

    role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    assert role is not None
    assert role.role == RoleEnum.editor
    assert role.is_inherited is False


@pytest.mark.asyncio
async def test_patch_inherited_role_promotes_to_direct(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_hierarchy: dict,
):
    """
    GIVEN a user with an inherited role on an OP
    WHEN PATCH /user-roles changes the role on that OP (cascade=false)
    THEN the role is updated AND becomes direct (is_inherited=False), so it
         stays visible in parentsOnly listings (it must not "disappear").
    """
    user_id = user_token["user"].id

    integration_db_session.add(
        UserRole(
            user_id=user_id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.reader,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.patch(
        build_api_url(BASE_URL),
        params={
            "userId": str(user_id),
            "opId": op_hierarchy["child"].id,
            "cascadeToDescendants": "false",
        },
        json={"role": "admin"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["isInherited"] is False

    role = await _get_user_roles(
        integration_db_session, user_id, op_hierarchy["child"].id
    )
    assert role is not None
    assert role.role == RoleEnum.admin
    assert role.is_inherited is False


# --- GET /users?opId= lists only direct members ---


@pytest.mark.asyncio
async def test_list_users_by_op_excludes_inherited_members(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    op_hierarchy: dict,
):
    """
    GIVEN one user with a DIRECT role on an OP and another with an INHERITED
          role on that same OP
    WHEN GET /users?opId=<that OP>
    THEN only the direct-role user is listed (team = direct members, not users
         who merely inherited a role from a parent OP)
    """
    direct_user = await UserFactory.create(
        session=integration_db_session,
        email="direct-member@fnccr.asso.fr",
        is_active=True,
    )
    inherited_user = await UserFactory.create(
        session=integration_db_session,
        email="inherited-member@fnccr.asso.fr",
        is_active=True,
    )

    integration_db_session.add(
        UserRole(
            user_id=direct_user.id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=False,
        )
    )
    integration_db_session.add(
        UserRole(
            user_id=inherited_user.id,
            op_id=op_hierarchy["child"].id,
            role=RoleEnum.editor,
            is_inherited=True,
        )
    )
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("users"),
        params={"opId": op_hierarchy["child"].id, "pageSize": 100},
    )
    assert response.status_code == 200, response.text

    listed_ids = {item["id"] for item in response.json()["items"]}
    assert str(direct_user.id) in listed_ids  # direct member is listed
    assert str(inherited_user.id) not in listed_ids  # inherited member excluded
