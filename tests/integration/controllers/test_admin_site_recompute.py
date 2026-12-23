"""Integration tests for the async admin recompute endpoints.

The Procrastinate queue is replaced by the shared in-memory connector
(``procrastinate_in_memory`` fixture): the defer chain runs for real
(queueing lock enforced, job rows inspectable) and the job manager reads
used by the live-status derivation work against it.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.enums.role import RoleEnum
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.models.admin_task_run import AdminTaskRun
from app.models.user_role import UserRole
from app.schemas.admin_task import (
    _ERROR_TRUNCATION_SUFFIX,
    ADMIN_TASK_RUN_MAX_ERROR_LENGTH,
)

from tests.utils import build_api_url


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
async def test_recompute_all_sites_returns_202_with_run_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """GIVEN an admin user
    WHEN POST /admin/sites/recompute is called
    THEN it returns 202 with runId, jobId, status='queued', a committed row
    and the triggering user (id + denormalized name) stored on the task run."""
    response = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )

    assert response.status_code == 202
    data = response.json()
    assert "runId" in data
    assert isinstance(data["jobId"], int)
    assert data["status"] == "queued"

    # The job really landed in the (in-memory) queue with both locks.
    job = procrastinate_in_memory.jobs[data["jobId"]]
    assert job["queueing_lock"] == "recompute-all-sites"
    assert job["lock"] == "recompute-all-sites"
    assert job["args"] == {
        "run_id": data["runId"],
        "task_name": "recompute_all_sites",
    }

    # The admin_task_run row is committed, attributed and linked to the job.
    await integration_db_session.commit()
    row = await _fetch_run_row(integration_db_session, data["runId"])
    assert row is not None
    assert row.task_name == "recompute_all_sites"
    assert row.status == "queued"
    assert row.triggered_by_id == user_token["user"].id
    assert row.triggered_by_name == "Test User"
    assert row.procrastinate_job_id == data["jobId"]


@pytest.mark.asyncio
async def test_recompute_all_sites_409_when_already_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN a recompute is already queued (queueing_lock)
    WHEN POST /admin/sites/recompute is called again
    THEN it returns 409 and leaves no orphan admin_task_run row."""
    first = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )
    second = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )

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
async def test_recompute_all_sites_drops_run_row_on_defer_failure(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the defer fails with an unexpected error (not AlreadyEnqueued)
    WHEN POST /admin/sites/recompute is called
    THEN the error propagates and no orphan admin_task_run row is left."""
    configured = MagicMock()
    configured.defer_async = AsyncMock(side_effect=RuntimeError("broker down"))
    with patch(
        "app.controllers.v1.routes.admin.run_admin_task.configure",
        return_value=configured,
    ):
        with pytest.raises(RuntimeError, match="broker down"):
            await admin_authenticated_async_client.post(
                build_api_url("admin/sites/recompute")
            )

    assert len(procrastinate_in_memory.jobs) == 0

    await integration_db_session.commit()
    count = (
        await integration_db_session.execute(
            text("SELECT count(*) FROM admin_task_run")
        )
    ).scalar_one()
    assert count == 0


@pytest.mark.asyncio
async def test_recompute_all_sites_409_when_already_running(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
    simulate_running_job,
):
    """GIVEN a recompute job currently executing on a live worker
    WHEN POST /admin/sites/recompute is called
    THEN it returns 409 (the queueing lock alone would not block it)."""
    first = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )
    assert first.status_code == 202
    simulate_running_job(first.json()["jobId"])

    second = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )

    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_recompute_all_sites_forbidden(
    authenticated_async_client: AsyncClient,
):
    """GIVEN a non-admin user
    WHEN POST /admin/sites/recompute is called
    THEN it returns 403."""
    response = await authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_get_task_run_returns_run(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an existing terminal admin task run with a triggering user
    WHEN GET /admin/task-runs/{run_id} is called
    THEN it returns the full run details including the triggering user."""
    run = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.succeeded.value,
        triggered_by_id=user_token["user"].id,
        triggered_by_name="Test User",
    )
    integration_db_session.add(run)
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url(f"admin/task-runs/{run.id}")
    )

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(run.id)
    assert data["taskName"] == "recompute_all_sites"
    assert data["status"] == "succeeded"
    assert data["triggeredById"] == str(user_token["user"].id)
    assert data["triggeredByName"] == "Test User"


@pytest.mark.asyncio
async def test_get_task_run_truncates_error_in_response_only(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN a failed task run whose stored error exceeds the API limit
    WHEN GET /admin/task-runs/{run_id} is called
    THEN the response error is truncated with a marker while the database
    row keeps the full error untouched."""
    full_error = "boom after long internals" + "x" * (
        ADMIN_TASK_RUN_MAX_ERROR_LENGTH + 500
    )
    run = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.failed.value,
        error=full_error,
    )
    integration_db_session.add(run)
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url(f"admin/task-runs/{run.id}")
    )

    assert response.status_code == 200
    assert response.json()["error"] == (
        full_error[:ADMIN_TASK_RUN_MAX_ERROR_LENGTH] + _ERROR_TRUNCATION_SUFFIX
    )

    # The database row keeps the full error (truncation is API-only).
    await integration_db_session.commit()
    row = await _fetch_run_row(integration_db_session, str(run.id))
    assert row.error == full_error


@pytest.mark.asyncio
async def test_get_task_run_derives_live_status_from_job(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
):
    """GIVEN a queued run whose Procrastinate job has been picked up (doing)
    WHEN GET /admin/task-runs/{run_id} is called
    THEN the status is derived live as 'running' even though the row says queued."""
    created = await admin_authenticated_async_client.post(
        build_api_url("admin/sites/recompute")
    )
    assert created.status_code == 202
    data = created.json()
    procrastinate_in_memory.jobs[data["jobId"]]["status"] = "doing"

    response = await admin_authenticated_async_client.get(
        build_api_url(f"admin/task-runs/{data['runId']}")
    )

    assert response.status_code == 200
    assert response.json()["status"] == "running"


@pytest.mark.asyncio
async def test_get_task_run_404_when_not_found(
    admin_authenticated_async_client: AsyncClient,
):
    """GIVEN a non-existent run_id
    WHEN GET /admin/task-runs/{run_id} is called
    THEN it returns 404."""
    response = await admin_authenticated_async_client.get(
        build_api_url(f"admin/task-runs/{uuid4()}")
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_list_task_runs_returns_runs(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN existing admin task runs
    WHEN GET /admin/task-runs is called
    THEN it returns the list of runs."""
    run1 = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.succeeded.value,
    )
    run2 = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.failed.value,
        error="something went wrong",
    )
    integration_db_session.add_all([run1, run2])
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("admin/task-runs")
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) >= 2
    task_names = {item["taskName"] for item in data["items"]}
    assert "recompute_all_sites" in task_names


@pytest.mark.asyncio
async def test_list_task_runs_truncates_error_in_response_only(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN a failed task run whose stored error exceeds the API limit
    WHEN GET /admin/task-runs is called
    THEN the listed error is truncated with a marker while the database
    row keeps the full error untouched."""
    full_error = "y" * (ADMIN_TASK_RUN_MAX_ERROR_LENGTH + 1)
    run = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.failed.value,
        error=full_error,
    )
    integration_db_session.add(run)
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("admin/task-runs"),
        params={"taskName": "recompute_all_sites"},
    )

    assert response.status_code == 200
    items = [i for i in response.json()["items"] if i["id"] == str(run.id)]
    assert len(items) == 1
    assert items[0]["error"] == (
        full_error[:ADMIN_TASK_RUN_MAX_ERROR_LENGTH] + _ERROR_TRUNCATION_SUFFIX
    )

    # The database row keeps the full error (truncation is API-only).
    await integration_db_session.commit()
    row = await _fetch_run_row(integration_db_session, str(run.id))
    assert row.error == full_error


@pytest.mark.asyncio
async def test_list_task_runs_with_filter(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN task runs with different task names
    WHEN GET /admin/task-runs?taskName=other_task is called
    THEN it returns only runs matching the filter."""
    run1 = AdminTaskRun(
        task_name="recompute_all_sites",
        status=WorkerJobStatusEnum.succeeded.value,
    )
    run2 = AdminTaskRun(
        task_name="other_task",
        status=WorkerJobStatusEnum.succeeded.value,
    )
    integration_db_session.add_all([run1, run2])
    await integration_db_session.commit()

    response = await admin_authenticated_async_client.get(
        build_api_url("admin/task-runs"),
        params={"taskName": "other_task"},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) >= 1
    for item in data["items"]:
        assert item["taskName"] == "other_task"
