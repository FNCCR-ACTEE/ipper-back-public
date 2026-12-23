"""Integration tests for the pending-user activation endpoint.

POST /users/{user_id}/activate is reserved to the global IPPER roles
(ipper_editor, ipper_admin) through the ``write`` permission on the
``administration`` module. It flips a pending account to active without
touching its preselected roles and without sending any email.
"""

from uuid import uuid4

from app.core.settings import get_cryptography_settings
from app.enums.role import RoleEnum
from app.models.user import User
from app.models.user_role import UserRole
from app.utils.jwt import create_access_token

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.utils.api import build_api_url


def _activate_url(user_id) -> str:
    return build_api_url(f"users/{user_id}/activate")


async def _make_user_with_role(
    integration_db_session,
    role: RoleEnum,
    op_id: str | None,
    slug: str,
) -> User:
    """Create an active user holding a single role, global when op_id is None."""
    user = await UserFactory.create(
        session=integration_db_session,
        email=f"activate-{slug}@test.fr",
        is_active=True,
        is_pending=False,
    )
    integration_db_session.add(UserRole(user_id=user.id, role=role, op_id=op_id))
    await integration_db_session.commit()
    return user


async def _client_for_role(
    async_integration_client,
    integration_db_session,
    role: RoleEnum,
    slug: str,
    op_scoped: bool = False,
):
    """Authenticate the shared client as a user holding the given role."""
    op_id = None
    if op_scoped:
        op = await OrganismePublicFactory.create(session=integration_db_session)
        op_id = op.id

    user = await _make_user_with_role(integration_db_session, role, op_id, slug)
    token = create_access_token(user, get_cryptography_settings())
    async_integration_client.headers["Authorization"] = f"Bearer {token}"
    return async_integration_client


async def _make_pending_user(integration_db_session, slug: str) -> User:
    """Create an activation target awaiting validation."""
    user = await UserFactory.create(
        session=integration_db_session,
        email=f"pending-{slug}@test.fr",
        is_active=False,
        is_pending=True,
    )
    await integration_db_session.commit()
    return user


class TestUserActivateAuthorization:
    """POST /users/{user_id}/activate — who may activate a pending account."""

    async def test_ipper_editor_can_activate(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user holding the global ipper_editor role
        WHEN activating a pending user
        THEN the activation succeeds
        """
        target = await _make_pending_user(integration_db_session, "auth-editor")
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_editor,
            "editor",
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 200

    async def test_ipper_admin_can_activate(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user holding the global ipper_admin role
        WHEN activating a pending user
        THEN the activation succeeds
        """
        target = await _make_pending_user(integration_db_session, "auth-admin")
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_admin,
            "admin",
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 200

    async def test_op_scoped_admin_is_rejected(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user holding the admin role scoped to an organisme public
        WHEN activating a pending user
        THEN the request is rejected with 403 and the target stays pending
        """
        target = await _make_pending_user(integration_db_session, "auth-op-admin")
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.admin,
            "op-admin",
            op_scoped=True,
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 403
        await integration_db_session.refresh(target)
        assert target.is_active is False
        assert target.is_pending is True

    async def test_unauthenticated_call_is_rejected(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN no authentication token
        WHEN activating a pending user
        THEN the request is rejected with 401
        """
        target = await _make_pending_user(integration_db_session, "auth-anon")
        async_integration_client.headers.pop("Authorization", None)

        response = await async_integration_client.post(_activate_url(target.id))

        assert response.status_code == 401


class TestUserActivateBehaviour:
    """POST /users/{user_id}/activate — state transitions and errors."""

    async def test_pending_user_is_activated(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user awaiting validation
        WHEN a superadmin activates the account
        THEN the response and the database show is_active=true, is_pending=false
        """
        target = await _make_pending_user(integration_db_session, "flow-ok")
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_editor,
            "flow-ok",
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 200
        body = response.json()
        assert body["isActive"] is True
        assert body["isPending"] is False
        await integration_db_session.refresh(target)
        assert target.is_active is True
        assert target.is_pending is False

    async def test_preselected_role_is_preserved(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a pending user with a preselected OP role
        WHEN a superadmin activates the account
        THEN the role is still there, unmodified
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        target = await _make_pending_user(integration_db_session, "flow-role")
        integration_db_session.add(
            UserRole(user_id=target.id, role=RoleEnum.editor, op_id=op.id)
        )
        await integration_db_session.commit()
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_admin,
            "flow-role",
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 200
        roles = response.json()["roles"]
        assert roles[op.id]["role"] == RoleEnum.editor.value

    async def test_already_active_user_returns_400(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user already active
        WHEN a superadmin tries to activate the account again
        THEN a 400 explicit error is returned and nothing changes in database
        """
        target = await UserFactory.create(
            session=integration_db_session,
            email="active-target@test.fr",
            is_active=True,
            is_pending=False,
        )
        await integration_db_session.commit()
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_editor,
            "flow-active-caller",
        )

        response = await client.post(_activate_url(target.id))

        assert response.status_code == 400
        assert "attente de validation" in response.json()["message"]
        await integration_db_session.refresh(target)
        assert target.is_active is True
        assert target.is_pending is False

    async def test_unknown_user_returns_404(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user id matching nobody
        WHEN a superadmin activates it
        THEN a 404 error is returned
        """
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_admin,
            "flow-404",
        )

        response = await client.post(_activate_url(uuid4()))

        assert response.status_code == 404
