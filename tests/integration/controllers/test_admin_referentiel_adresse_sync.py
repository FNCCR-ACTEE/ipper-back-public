"""Integration tests for the admin address referentiel sync endpoints.

The Procrastinate queue is replaced by the shared in-memory connector: the
defer chain runs for real (queueing lock enforced, job rows inspectable) and
the running-job guard reads work against it.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.controllers.v1.routes import admin as admin_route
from app.db.database_util import async_insert_and_commit
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user_role import UserRole
from app.worker.tasks.referentiel_adresse_sync import REFERENTIEL_ADRESSE_SYNC_LOCK

from tests.utils import build_api_url


BAN_URL = "admin/referentiels/adresses/sync"
BDNB_URL = "admin/referentiels/adresses-bdnb/sync"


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
def sync_settings(monkeypatch):
    """Force the settings the two triggers read."""

    def _apply(*, ban_enabled: bool = True, bdnb_enabled: bool = True) -> None:
        monkeypatch.setattr(
            admin_route,
            "get_rnb_referentiel_settings",
            lambda: SimpleNamespace(
                ban_sync_enabled=ban_enabled,
                bdnb_sync_enabled=bdnb_enabled,
            ),
        )

    return _apply


@pytest.fixture
async def op_admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Give the authenticated user an OP administrator role, and no global one."""
    op = OrganismePublic(
        id="222000222",
        nom="Commune AdminSync",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)
    await async_insert_and_commit(
        integration_db_session,
        UserRole(user_id=user_token["user"].id, role=RoleEnum.admin, op_id=op.id),
    )
    return authenticated_async_client


async def _fetch_run_row(integration_db_session: AsyncSession, run_id: str):
    await integration_db_session.commit()
    stmt = text("SELECT * FROM admin_task_run WHERE id = :run_id")
    result = await integration_db_session.execute(stmt, {"run_id": UUID(run_id)})
    return result.fetchone()


async def _run_count(integration_db_session: AsyncSession) -> int:
    await integration_db_session.commit()
    return (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()


class TestBanSyncEndpoint:
    async def test_returns_202_and_enqueues_with_the_shared_lock(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN an admin user and an enabled sync
        WHEN POST /admin/referentiels/adresses/sync is called
        THEN it returns 202 with a committed, attributed run row and a job
        carrying the shared lock and the default params."""
        sync_settings()

        response = await admin_authenticated_async_client.post(build_api_url(BAN_URL))

        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "queued"
        assert isinstance(data["jobId"], int)

        job = procrastinate_in_memory.jobs[data["jobId"]]
        assert job["queueing_lock"] == REFERENTIEL_ADRESSE_SYNC_LOCK
        assert job["lock"] == REFERENTIEL_ADRESSE_SYNC_LOCK
        assert job["args"] == {
            "run_id": data["runId"],
            "task_name": "sync_referentiel_adresse",
            "params": {
                "dry_run": False,
                "force": False,
                "allow_mass_delete": False,
            },
        }

        row = await _fetch_run_row(integration_db_session, data["runId"])
        assert row is not None
        assert row.task_name == "sync_referentiel_adresse"
        assert row.status == "queued"
        assert row.triggered_by_id == user_token["user"].id
        assert row.triggered_by_name == "Test User"
        assert row.procrastinate_job_id == data["jobId"]

    async def test_forwards_the_camel_case_query_params(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN dryRun, force and allowMassDelete query params
        WHEN the trigger is called
        THEN the job carries the three flags as the service keyword names."""
        sync_settings()

        response = await admin_authenticated_async_client.post(
            build_api_url(BAN_URL),
            params={"dryRun": "true", "force": "true", "allowMassDelete": "true"},
        )

        assert response.status_code == 202
        job = procrastinate_in_memory.jobs[response.json()["jobId"]]
        assert job["args"]["params"] == {
            "dry_run": True,
            "force": True,
            "allow_mass_delete": True,
        }

    async def test_409_when_the_sync_is_disabled(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN BAN_SYNC_ENABLED=false
        WHEN the trigger is called
        THEN it is refused with 409 and leaves no run row nor job."""
        sync_settings(ban_enabled=False)

        response = await admin_authenticated_async_client.post(build_api_url(BAN_URL))

        assert response.status_code == 409
        assert "BAN_SYNC_ENABLED=false" in response.json()["detail"]
        assert len(procrastinate_in_memory.jobs) == 0
        assert await _run_count(integration_db_session) == 0

    async def test_409_when_already_queued(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN a sync already waiting in the queue
        WHEN the trigger is called again
        THEN it is refused with 409 and leaves the queued run alone."""
        sync_settings()

        first = await admin_authenticated_async_client.post(build_api_url(BAN_URL))
        second = await admin_authenticated_async_client.post(build_api_url(BAN_URL))

        assert first.status_code == 202
        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1
        assert await _run_count(integration_db_session) == 1

    async def test_409_when_already_running(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        simulate_running_job,
        sync_settings,
    ):
        """GIVEN a sync executing on a live worker
        WHEN the trigger is called again
        THEN it is refused with 409 (the queueing lock alone would not)."""
        sync_settings()
        first = await admin_authenticated_async_client.post(build_api_url(BAN_URL))
        assert first.status_code == 202
        simulate_running_job(first.json()["jobId"])

        second = await admin_authenticated_async_client.post(build_api_url(BAN_URL))

        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1

    async def test_an_unexpected_defer_failure_leaves_no_run_row(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        sync_settings,
    ):
        """GIVEN the defer fails for a reason other than the queueing lock
        WHEN the trigger is called
        THEN the error surfaces and the run row is deleted."""
        sync_settings()
        task = MagicMock()
        task.configure.return_value.defer_async = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        with patch.object(admin_route, "run_admin_task", task):
            with pytest.raises(RuntimeError, match="boom"):
                await admin_authenticated_async_client.post(build_api_url(BAN_URL))
        assert await _run_count(integration_db_session) == 0


class TestBdnbSyncEndpoint:
    async def test_returns_202_and_enqueues_with_the_shared_lock(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN an admin user and an enabled reload
        WHEN POST /admin/referentiels/adresses-bdnb/sync is called
        THEN it returns 202 with an attributed run row and a job carrying the
        shared lock and the default params."""
        sync_settings()

        response = await admin_authenticated_async_client.post(build_api_url(BDNB_URL))

        assert response.status_code == 202
        data = response.json()
        job = procrastinate_in_memory.jobs[data["jobId"]]
        assert job["queueing_lock"] == REFERENTIEL_ADRESSE_SYNC_LOCK
        assert job["lock"] == REFERENTIEL_ADRESSE_SYNC_LOCK
        assert job["args"] == {
            "run_id": data["runId"],
            "task_name": "sync_referentiel_adresse_bdnb",
            "params": {"force": False},
        }
        row = await _fetch_run_row(integration_db_session, data["runId"])
        assert row.task_name == "sync_referentiel_adresse_bdnb"
        assert row.triggered_by_name == "Test User"

    async def test_forwards_the_force_flag(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN force=true
        WHEN the reload is triggered
        THEN the job carries ``force`` as the service keyword name."""
        sync_settings()

        response = await admin_authenticated_async_client.post(
            build_api_url(BDNB_URL), params={"force": "true"}
        )

        assert response.status_code == 202
        job = procrastinate_in_memory.jobs[response.json()["jobId"]]
        assert job["args"]["params"] == {"force": True}

    async def test_409_when_the_sync_is_disabled(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN BDNB_SYNC_ENABLED=false
        WHEN the reload is triggered
        THEN it is refused with 409 and leaves no run row nor job."""
        sync_settings(bdnb_enabled=False)

        response = await admin_authenticated_async_client.post(build_api_url(BDNB_URL))

        assert response.status_code == 409
        assert "BDNB_SYNC_ENABLED=false" in response.json()["detail"]
        assert len(procrastinate_in_memory.jobs) == 0
        assert await _run_count(integration_db_session) == 0

    async def test_shares_its_lock_with_the_ban_sync(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        sync_settings,
    ):
        """GIVEN a BAN merge already queued
        WHEN the BDNB reload is triggered
        THEN it is refused with 409: the merge reads the BDNB table."""
        sync_settings()
        first = await admin_authenticated_async_client.post(build_api_url(BAN_URL))
        assert first.status_code == 202

        second = await admin_authenticated_async_client.post(build_api_url(BDNB_URL))

        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1


class TestAuthorization:
    async def test_anonymous_callers_get_401(
        self, async_integration_client: AsyncClient, sync_settings
    ):
        """GIVEN a caller with no Authorization header
        WHEN either trigger is called
        THEN both are refused with 401."""
        sync_settings()
        async_integration_client.headers.pop("Authorization", None)

        for url in (BAN_URL, BDNB_URL):
            response = await async_integration_client.post(build_api_url(url))

            assert response.status_code == 401

    async def test_callers_without_any_role_get_403(
        self, authenticated_async_client: AsyncClient, sync_settings
    ):
        """GIVEN an authenticated user with no role
        WHEN either trigger is called
        THEN both are refused with 403."""
        sync_settings()

        for url in (BAN_URL, BDNB_URL):
            response = await authenticated_async_client.post(build_api_url(url))

            assert response.status_code == 403

    async def test_an_op_admin_without_a_global_role_gets_403(
        self, op_admin_authenticated_async_client: AsyncClient, sync_settings
    ):
        """GIVEN an OP administrator, who holds no global role
        WHEN either trigger is called
        THEN both are refused with 403: the administration module is global."""
        sync_settings()

        for url in (BAN_URL, BDNB_URL):
            response = await op_admin_authenticated_async_client.post(
                build_api_url(url)
            )

            assert response.status_code == 403
