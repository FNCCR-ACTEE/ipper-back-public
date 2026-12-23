"""Integration tests for the async admin Enedis backfill endpoint.

The Procrastinate queue is replaced by the shared in-memory connector
(``procrastinate_in_memory`` fixture): the defer chain runs for real
(queueing lock enforced, job rows inspectable) and the job manager reads
used by the running-job guard work against it.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.utils import build_api_url


BACKFILL_URL = "admin/enedis/backfill"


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


async def _fetch_run_row(integration_db_session: AsyncSession, run_id: str):
    stmt = text("SELECT * FROM admin_task_run WHERE id = :run_id")
    result = await integration_db_session.execute(stmt, {"run_id": UUID(run_id)})
    return result.fetchone()


@pytest.mark.asyncio
async def test_backfill_enedis_consents_returns_202_with_run_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """GIVEN an admin user
    WHEN POST /admin/enedis/backfill is called
    THEN it returns 202 with runId, jobId, status='queued', a committed row
    and the triggering user (id + denormalized name) stored on the task run."""
    response = await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))

    assert response.status_code == 202
    data = response.json()
    assert "runId" in data
    assert isinstance(data["jobId"], int)
    assert data["status"] == "queued"

    # The job really landed in the (in-memory) queue with both locks.
    job = procrastinate_in_memory.jobs[data["jobId"]]
    assert job["queueing_lock"] == "backfill-enedis-consents"
    assert job["lock"] == "backfill-enedis-consents"
    assert job["args"] == {
        "run_id": data["runId"],
        "task_name": "backfill_enedis_consents",
    }

    # The admin_task_run row is committed, attributed and linked to the job.
    await integration_db_session.commit()
    row = await _fetch_run_row(integration_db_session, data["runId"])
    assert row is not None
    assert row.task_name == "backfill_enedis_consents"
    assert row.status == "queued"
    assert row.triggered_by_id == user_token["user"].id
    assert row.triggered_by_name == "Test User"
    assert row.procrastinate_job_id == data["jobId"]


@pytest.mark.asyncio
async def test_backfill_enedis_consents_409_when_already_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN a backfill sweep is already queued (queueing_lock)
    WHEN POST /admin/enedis/backfill is called again
    THEN it returns 409 and leaves no orphan admin_task_run row."""
    first = await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))
    second = await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))

    assert first.status_code == 202
    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 1


@pytest.mark.asyncio
async def test_backfill_enedis_consents_409_when_already_running(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
    simulate_running_job,
):
    """GIVEN a backfill job currently executing on a live worker
    WHEN POST /admin/enedis/backfill is called
    THEN it returns 409 (the queueing lock alone would not block it)."""
    first = await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))
    assert first.status_code == 202
    simulate_running_job(first.json()["jobId"])

    second = await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))

    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_backfill_enedis_consents_drops_run_row_on_defer_failure(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the defer fails with an unexpected error (not AlreadyEnqueued)
    WHEN POST /admin/enedis/backfill is called
    THEN the error propagates and no orphan admin_task_run row is left."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(side_effect=RuntimeError("broker down"))
    with patch(
        "app.controllers.v1.routes.admin.run_admin_task.configure",
        return_value=configured,
    ):
        with pytest.raises(RuntimeError, match="broker down"):
            await admin_authenticated_async_client.post(build_api_url(BACKFILL_URL))

    assert len(procrastinate_in_memory.jobs) == 0

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_backfill_enedis_consents_503_when_sync_disabled(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the global kill switch ENEDIS_SGE_SYNC_ENABLED is off
    WHEN POST /admin/enedis/backfill is called
    THEN it returns 503 without queueing a job nor creating a run row."""
    with patch(
        "app.controllers.v1.routes.admin.get_enedis_sge_settings",
        return_value=SimpleNamespace(sync_enabled=False),
    ):
        response = await admin_authenticated_async_client.post(
            build_api_url(BACKFILL_URL)
        )

    assert response.status_code == 503
    assert len(procrastinate_in_memory.jobs) == 0

    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_backfill_enedis_consents_forbidden(
    authenticated_async_client: AsyncClient,
):
    """GIVEN a non-admin user
    WHEN POST /admin/enedis/backfill is called
    THEN it returns 403."""
    response = await authenticated_async_client.post(build_api_url(BACKFILL_URL))
    assert response.status_code == 403
