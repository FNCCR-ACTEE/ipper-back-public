"""Integration tests for the on-demand adoption emails sweep (IS-2226).

The Procrastinate queue is replaced by the shared in-memory connector
(``procrastinate_in_memory`` fixture): the defer chain runs for real
(queueing lock enforced, job rows inspectable).
"""

from uuid import UUID

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.enums.role import RoleEnum
from app.models.user_role import UserRole
from app.services.adoption_email import ADOPTION_EMAIL_LOCK
from app.worker.tasks.adoption_email import send_adoption_emails_daily

from tests.utils import build_api_url


SEND_URL = "admin/adoption-emails/send"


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


async def _count_runs(integration_db_session: AsyncSession) -> int:
    await integration_db_session.commit()
    result = await integration_db_session.execute(
        text("SELECT count(*) FROM admin_task_run")
    )
    return result.scalar_one()


@pytest.mark.asyncio
async def test_send_adoption_emails_returns_202_with_run_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """GIVEN an admin user
    WHEN POST /admin/adoption-emails/send is called
    THEN it returns 202 and the sweep is queued under the lock of the daily
    sweep, with a committed run row attributed to the admin."""
    response = await admin_authenticated_async_client.post(build_api_url(SEND_URL))

    assert response.status_code == 202
    data = response.json()
    assert data["status"] == "queued"

    job = procrastinate_in_memory.jobs[data["jobId"]]
    assert job["queueing_lock"] == ADOPTION_EMAIL_LOCK
    assert job["lock"] == ADOPTION_EMAIL_LOCK
    assert job["args"] == {
        "run_id": data["runId"],
        "task_name": "send_adoption_emails",
    }

    await integration_db_session.commit()
    row = (
        await integration_db_session.execute(
            text("SELECT * FROM admin_task_run WHERE id = :run_id"),
            {"run_id": UUID(data["runId"])},
        )
    ).fetchone()
    assert row.task_name == "send_adoption_emails"
    assert row.status == "queued"
    assert row.triggered_by_id == user_token["user"].id
    assert row.procrastinate_job_id == data["jobId"]


@pytest.mark.asyncio
async def test_send_adoption_emails_409_when_already_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN an on-demand sweep already queued
    WHEN POST /admin/adoption-emails/send is called again
    THEN it returns 409 and leaves no orphan admin_task_run row."""
    first = await admin_authenticated_async_client.post(build_api_url(SEND_URL))
    second = await admin_authenticated_async_client.post(build_api_url(SEND_URL))

    assert first.status_code == 202
    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1
    assert await _count_runs(integration_db_session) == 1


@pytest.mark.asyncio
async def test_send_adoption_emails_409_when_already_running(
    admin_authenticated_async_client: AsyncClient,
    procrastinate_in_memory,
    simulate_running_job,
):
    """GIVEN a sweep currently executing on a live worker
    WHEN POST /admin/adoption-emails/send is called
    THEN it returns 409 (the queueing lock alone would not block it)."""
    first = await admin_authenticated_async_client.post(build_api_url(SEND_URL))
    assert first.status_code == 202
    simulate_running_job(first.json()["jobId"])

    second = await admin_authenticated_async_client.post(build_api_url(SEND_URL))

    assert second.status_code == 409
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_send_adoption_emails_409_when_the_daily_sweep_is_queued(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN the daily sweep deferred by the scheduler (same lock, no
    admin_task_run row)
    WHEN POST /admin/adoption-emails/send is called
    THEN it returns 409 naming the blocking job: the two sweeps never
    overlap, so a user cannot be served twice."""
    job_id = await send_adoption_emails_daily.configure(
        queueing_lock=ADOPTION_EMAIL_LOCK
    ).defer_async(timestamp=0)

    response = await admin_authenticated_async_client.post(build_api_url(SEND_URL))

    assert response.status_code == 409
    assert f"procrastinate job {job_id}, status: todo" in response.json()["detail"]
    assert await _count_runs(integration_db_session) == 0


@pytest.mark.asyncio
async def test_send_adoption_emails_forbidden(
    authenticated_async_client: AsyncClient,
):
    """GIVEN a non-admin user
    WHEN POST /admin/adoption-emails/send is called
    THEN it returns 403."""
    response = await authenticated_async_client.post(build_api_url(SEND_URL))
    assert response.status_code == 403
