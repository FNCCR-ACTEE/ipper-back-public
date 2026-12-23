"""Integration tests for the async admin GRDF access rights sync endpoint.

Same harness as ``test_admin_enedis_backfill``: the Procrastinate queue is
the shared in-memory connector, so the defer chain runs for real (queueing
lock enforced, job rows inspectable).
"""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.constants.grdf import GRDF_SYNC_DROITS_LOCK
from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.utils import build_api_url


URL = "admin/grdf/sync-droits"
TASK_NAME = "sync_grdf_droits"
LOCK = GRDF_SYNC_DROITS_LOCK


@pytest.fixture(autouse=True)
def grdf_sync_enabled():
    """The kill switch defaults are environment dependent: force it on."""
    with patch(
        "app.controllers.v1.routes.admin.get_grdf_adict_settings",
        return_value=SimpleNamespace(sync_enabled=True),
    ):
        yield


@pytest.fixture
async def admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Promote the already-authenticated user to ipper_admin global role."""
    integration_db_session.add(
        UserRole(user_id=user_token["user"].id, role=RoleEnum.ipper_admin, op_id=None)
    )
    await integration_db_session.commit()
    return authenticated_async_client


async def _count_runs(integration_db_session: AsyncSession) -> int:
    return (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_returns_202_with_run_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """GIVEN an admin user
    WHEN POST /admin/grdf/sync-droits is called
    THEN it returns 202 with a queued job holding both locks and a committed,
    attributed admin_task_run row."""
    response = await admin_authenticated_async_client.post(build_api_url(URL))

    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "queued"

    job = procrastinate_in_memory.jobs[data["jobId"]]
    assert job["queueing_lock"] == LOCK
    assert job["lock"] == LOCK
    assert job["args"] == {"run_id": data["runId"], "task_name": TASK_NAME}

    await integration_db_session.commit()
    row = (
        await integration_db_session.execute(
            text("SELECT * FROM admin_task_run WHERE id = :run_id"),
            {"run_id": UUID(data["runId"])},
        )
    ).fetchone()
    assert row is not None
    assert row.task_name == TASK_NAME
    assert row.status == "queued"
    assert row.triggered_by_id == user_token["user"].id
    assert row.procrastinate_job_id == data["jobId"]


@pytest.mark.asyncio
async def test_409_when_already_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the task is already queued
    WHEN POST /admin/grdf/sync-droits is called again
    THEN it returns 409 and leaves no orphan admin_task_run row."""
    first = await admin_authenticated_async_client.post(build_api_url(URL))
    second = await admin_authenticated_async_client.post(build_api_url(URL))

    assert first.status_code == 202
    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1
    await integration_db_session.commit()
    assert await _count_runs(integration_db_session) == 1


@pytest.mark.asyncio
async def test_409_when_already_running(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
    simulate_running_job,
):
    """GIVEN the task is executing on a live worker
    WHEN POST /admin/grdf/sync-droits is called
    THEN it returns 409 (the queueing lock alone would not block it)."""
    first = await admin_authenticated_async_client.post(build_api_url(URL))
    assert first.status_code == 202
    simulate_running_job(first.json()["jobId"])

    second = await admin_authenticated_async_client.post(build_api_url(URL))

    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_503_when_sync_disabled(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the global kill switch GRDF_ADICT_SYNC_ENABLED is off
    WHEN POST /admin/grdf/sync-droits is called
    THEN it returns 503 without queueing a job nor creating a run row."""
    with patch(
        "app.controllers.v1.routes.admin.get_grdf_adict_settings",
        return_value=SimpleNamespace(sync_enabled=False),
    ):
        response = await admin_authenticated_async_client.post(build_api_url(URL))

    assert response.status_code == 503
    assert len(procrastinate_in_memory.jobs) == 0
    assert await _count_runs(integration_db_session) == 0


@pytest.mark.asyncio
async def test_forbidden_for_a_non_admin(authenticated_async_client: AsyncClient):
    """GIVEN a non-admin user
    WHEN POST /admin/grdf/sync-droits is called
    THEN it returns 403."""
    response = await authenticated_async_client.post(build_api_url(URL))

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_409_when_the_daily_sync_is_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the periodic ``grdf_sync_droits_daily`` job is waiting
    WHEN POST /admin/grdf/sync-droits is called
    THEN it returns 409: both runs share one lock and never overlap."""
    from app.worker.tasks.grdf_droit_acces import grdf_sync_droits_daily

    await grdf_sync_droits_daily.configure(
        queueing_lock=GRDF_SYNC_DROITS_LOCK, lock=GRDF_SYNC_DROITS_LOCK
    ).defer_async(timestamp=1_750_000_000)

    response = await admin_authenticated_async_client.post(build_api_url(URL))

    assert response.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1
    assert await _count_runs(integration_db_session) == 0
