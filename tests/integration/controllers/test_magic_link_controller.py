"""Integration tests for the magic link login endpoints (review apps POC).

POST /api/v1/auth/magic-link emails a short-lived scoped JWT to an existing
account; POST /api/v1/auth/magic-link/consume exchanges it for the regular
application session (same contract as /auth/login). Both are guarded by the
MAGIC_LINK_ENABLED flag and a hard ADEME blocklist.
"""

import pytest
from sqlalchemy import select

from app.core.settings import Settings, get_cryptography_settings, get_settings
from app.db.database_util import async_insert_and_commit
from app.models.session import SessionUser
from app.utils.jwt import create_magic_link_token
from app.worker.tasks.magic_link_task import send_magic_link

from tests.utils.api import build_api_url


@pytest.fixture
def magic_link_enabled(integration_app):
    """Force the magic link flag on, whatever the ambient .env says."""
    integration_app.dependency_overrides[get_settings] = lambda: Settings(
        environment="local", magic_link_enabled=True
    )
    yield
    integration_app.dependency_overrides.pop(get_settings, None)


@pytest.fixture
def magic_link_disabled(integration_app):
    """Force the magic link flag off, whatever the ambient .env says."""
    integration_app.dependency_overrides[get_settings] = lambda: Settings(
        environment="local", magic_link_enabled=False
    )
    yield
    integration_app.dependency_overrides.pop(get_settings, None)


class TestMagicLinkGuard:
    """The flag and the ADEME blocklist close both endpoints."""

    async def test_request_refused_when_flag_disabled(
        self, magic_link_disabled, async_integration_client
    ):
        """
        GIVEN the magic link flag disabled
        WHEN requesting a magic link
        THEN the endpoint answers 403
        """
        response = await async_integration_client.post(
            build_api_url("auth/magic-link"),
            json={"email": "someone@fnccr.asso.fr"},
        )

        assert response.status_code == 403

    async def test_consume_refused_on_ademe_environment(
        self, integration_app, async_integration_client
    ):
        """
        GIVEN an ADEME environment with the flag force-enabled
        WHEN consuming a magic link token
        THEN the hard blocklist answers 403
        """
        integration_app.dependency_overrides[get_settings] = lambda: Settings(
            environment="ademe-recette", magic_link_enabled=True
        )

        response = await async_integration_client.post(
            build_api_url("auth/magic-link/consume"),
            json={"token": "whatever"},
        )

        assert response.status_code == 403


class TestMagicLinkRequest:
    """POST /auth/magic-link — uniform 202, no account enumeration."""

    async def test_uniform_202_for_known_and_unknown_emails(
        self,
        magic_link_enabled,
        async_integration_client,
        user_token,
        procrastinate_in_memory,
    ):
        """
        GIVEN an existing account and an unknown email
        WHEN requesting a magic link for each
        THEN both answers are byte-identical 202s (anti-enumeration) and only
        the existing account gets a job queued on the worker, carrying its user
        id alone so no credential is persisted in procrastinate_jobs
        """
        known = await async_integration_client.post(
            build_api_url("auth/magic-link"),
            json={"email": user_token["user"].email},
        )
        unknown = await async_integration_client.post(
            build_api_url("auth/magic-link"),
            json={"email": "does-not-exist@fnccr.asso.fr"},
        )

        [job] = procrastinate_in_memory.jobs.values()
        assert job["task_name"] == send_magic_link.name
        assert job["args"] == {"user_id": str(user_token["user"].id)}

        assert known.status_code == 202
        assert unknown.status_code == 202
        assert known.content == unknown.content


class TestMagicLinkConsume:
    """POST /auth/magic-link/consume — session creation and token partition."""

    async def test_valid_token_opens_a_working_session(
        self,
        magic_link_enabled,
        async_integration_client,
        new_user,
        integration_db_session,
    ):
        """
        GIVEN a magic link token for an existing user
        WHEN consuming it
        THEN a session row is created and the returned access token works on /auth/me
        """
        user = await async_insert_and_commit(integration_db_session, new_user)
        token = create_magic_link_token(str(user.id), get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url("auth/magic-link/consume"),
            json={"token": token},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["user"]["email"] == user.email
        assert body["idTokenProconnect"] == ""
        assert body["refreshToken"]

        sessions = (
            (
                await integration_db_session.execute(
                    select(SessionUser).where(
                        SessionUser.user_id == user.id,
                        SessionUser.is_active.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(sessions) == 1

        me_response = await async_integration_client.get(
            build_api_url("auth/me"),
            headers={"Authorization": f"Bearer {body['accessToken']}"},
        )
        assert me_response.status_code == 200
        assert me_response.json()["email"] == user.email

    async def test_inactive_user_is_refused(
        self,
        magic_link_enabled,
        async_integration_client,
        new_user,
        integration_db_session,
    ):
        """
        GIVEN a valid magic link token for a deactivated account
        WHEN consuming it
        THEN the endpoint answers 401 and no session row is created
        """
        new_user.is_active = False
        user = await async_insert_and_commit(integration_db_session, new_user)
        token = create_magic_link_token(str(user.id), get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url("auth/magic-link/consume"),
            json={"token": token},
        )

        assert response.status_code == 401
        sessions = (
            (
                await integration_db_session.execute(
                    select(SessionUser).where(SessionUser.user_id == user.id)
                )
            )
            .scalars()
            .all()
        )
        assert sessions == []

    async def test_logout_after_magic_link_session_skips_proconnect(
        self,
        magic_link_enabled,
        async_integration_client,
        new_user,
        integration_db_session,
    ):
        """
        GIVEN a session opened via magic link (no ProConnect id token)
        WHEN logging out
        THEN logout_url is null so the front falls back to its own login page
        """
        user = await async_insert_and_commit(integration_db_session, new_user)
        token = create_magic_link_token(str(user.id), get_cryptography_settings())

        consume = await async_integration_client.post(
            build_api_url("auth/magic-link/consume"),
            json={"token": token},
        )
        assert consume.status_code == 200

        logout = await async_integration_client.post(
            build_api_url("auth/logout"),
            headers={"Authorization": f"Bearer {consume.json()['accessToken']}"},
        )

        assert logout.status_code == 200
        assert logout.json()["logout_url"] is None

    async def test_regular_access_token_is_refused(
        self, magic_link_enabled, async_integration_client, user_token
    ):
        """
        GIVEN a regular access token passed as a magic link token
        WHEN consuming it
        THEN the scope check refuses it with a 401
        """
        response = await async_integration_client.post(
            build_api_url("auth/magic-link/consume"),
            json={"token": user_token["access_token"]},
        )

        assert response.status_code == 401

    async def test_magic_link_token_is_refused_as_bearer(
        self, async_integration_client, new_user, integration_db_session
    ):
        """
        GIVEN a magic link token used as a Bearer access token
        WHEN calling a regular authenticated endpoint
        THEN the scope partition refuses it with a 401
        """
        user = await async_insert_and_commit(integration_db_session, new_user)
        magic_token = create_magic_link_token(str(user.id), get_cryptography_settings())

        response = await async_integration_client.get(
            build_api_url("auth/me"),
            headers={"Authorization": f"Bearer {magic_token}"},
        )

        assert response.status_code == 401
