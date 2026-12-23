"""Integration tests for the async admin adresse sync endpoint.

The Procrastinate queue is replaced by the shared in-memory connector
(``procrastinate_in_memory`` fixture): the defer chain runs for real
(queueing lock enforced, job rows inspectable) and the job manager reads
used by the running-job guard work against it.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.enums.role import RoleEnum
from app.models.user_role import UserRole
from app.worker.tasks.admin_task import run_admin_task

from tests.utils import build_api_url


SYNC_URL = "admin/adresses/sync"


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
async def test_sync_adresses_returns_202_with_run_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """GIVEN an admin user
    WHEN POST /admin/adresses/sync is called
    THEN it returns 202 with runId, jobId, status='queued', a committed row
    and the triggering user (id + denormalized name) stored on the task run."""
    response = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

    assert response.status_code == 202
    data = response.json()
    assert "runId" in data
    assert isinstance(data["jobId"], int)
    assert data["status"] == "queued"

    # The job really landed in the (in-memory) queue with both locks.
    job = procrastinate_in_memory.jobs[data["jobId"]]
    assert job["queueing_lock"] == "adresse-sync"
    assert job["lock"] == "adresse-sync"
    assert job["args"] == {
        "run_id": data["runId"],
        "task_name": "sync_adresses",
    }

    # The admin_task_run row is committed, attributed and linked to the job.
    await integration_db_session.commit()
    row = await _fetch_run_row(integration_db_session, data["runId"])
    assert row is not None
    assert row.task_name == "sync_adresses"
    assert row.status == "queued"
    assert row.triggered_by_id == user_token["user"].id
    assert row.triggered_by_name == "Test User"
    assert row.procrastinate_job_id == data["jobId"]


@pytest.mark.asyncio
async def test_sync_adresses_409_when_already_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN a sync is already queued (queueing_lock)
    WHEN POST /admin/adresses/sync is called again
    THEN it returns 409 and leaves no orphan admin_task_run row."""
    first = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))
    second = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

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
async def test_sync_adresses_409_when_already_running(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
    simulate_running_job,
):
    """GIVEN a sync job currently executing on a live worker
    WHEN POST /admin/adresses/sync is called
    THEN it returns 409 (the queueing lock alone would not block it)."""
    first = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))
    assert first.status_code == 202
    simulate_running_job(first.json()["jobId"])

    second = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1


async def _defer_foreign_lock_job(procrastinate_in_memory) -> int:
    """Defer a job holding the ``adresse-sync`` queueing lock without any
    ``admin_task_run`` row — i.e. what the periodic cron task produces.

    ``sync_adresses_periodic`` defers with the same queueing lock as the
    manual endpoint and never writes to ``admin_task_run``; deferring the
    generic runner directly reproduces that queue state.
    """
    return await run_admin_task.configure(
        queueing_lock="adresse-sync", lock="adresse-sync"
    ).defer_async(run_id=str(uuid4()), task_name="sync_adresses")


@pytest.mark.asyncio
async def test_sync_adresses_409_names_periodic_queued_job_without_run_row(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the periodic cron deferred a sync (queueing lock held, todo)
    with no admin_task_run row of its own
    WHEN POST /admin/adresses/sync is called
    THEN it returns 409 and the detail names the invisible blocking job,
    leaving no orphan admin_task_run row behind."""
    job_id = await _defer_foreign_lock_job(procrastinate_in_memory)

    response = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

    assert response.status_code == 409
    assert f"procrastinate job {job_id}, status: todo" in response.json()["detail"]

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_sync_adresses_ignores_stalled_doing_job_without_run_row(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN a worker crash left a sync job stuck in ``doing`` with no live
    worker (no run row either — the periodic cron job shape)
    WHEN POST /admin/adresses/sync is called
    THEN the stalled job holds nothing: the sync is enqueued (202) instead
    of being blocked forever, and a run row is committed for it."""
    job_id = await _defer_foreign_lock_job(procrastinate_in_memory)
    procrastinate_in_memory.jobs[job_id]["status"] = "doing"
    # No worker registration: the job's worker row was pruned after the
    # crash (worker_id NULL) — the production zombie shape.

    response = await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

    assert response.status_code == 202
    assert len(procrastinate_in_memory.jobs) == 2
    assert procrastinate_in_memory.jobs[job_id]["status"] == "doing"

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 1


@pytest.mark.asyncio
async def test_sync_adresses_drops_run_row_on_defer_failure(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the defer fails with an unexpected error (not AlreadyEnqueued)
    WHEN POST /admin/adresses/sync is called
    THEN the error propagates and no orphan admin_task_run row is left."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(side_effect=RuntimeError("broker down"))
    with patch(
        "app.controllers.v1.routes.admin.run_admin_task.configure",
        return_value=configured,
    ):
        with pytest.raises(RuntimeError, match="broker down"):
            await admin_authenticated_async_client.post(build_api_url(SYNC_URL))

    assert len(procrastinate_in_memory.jobs) == 0

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_sync_adresses_forbidden(
    authenticated_async_client: AsyncClient,
):
    """GIVEN a non-admin user
    WHEN POST /admin/adresses/sync is called
    THEN it returns 403."""
    response = await authenticated_async_client.post(build_api_url(SYNC_URL))
    assert response.status_code == 403
