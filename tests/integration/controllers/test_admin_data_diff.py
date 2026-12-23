"""Integration tests for the admin data-diff endpoints.

Real backend database; the Procrastinate queue is replaced by the shared
in-memory connector, so the defer chain runs for real (queueing lock enforced,
job rows inspectable) and the running-job guard reads work against it.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.v1.routes import admin as admin_route
from app.enums.data_diff import DataDiffStatusEnum
from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.factory.data_diff import DataDiffFactory
from tests.utils import build_api_url


STATS_URL = "admin/data-diff/stats"
LIST_URL = "admin/data-diff"
DRAIN_URL = "admin/data-diff/external/drain"

#: The shared lock of the periodic task and of the manual trigger.
LOCK = "data-diff-external"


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
def drain_settings(monkeypatch):
    """Force the settings the drain trigger reads."""

    def _apply(*, enabled: bool = True) -> None:
        monkeypatch.setattr(
            admin_route,
            "get_rnb_referentiel_settings",
            lambda: SimpleNamespace(
                data_diff_external_enabled=enabled,
            ),
        )

    return _apply


async def _create_diff(session: AsyncSession, **overrides):
    values = {
        "table_name": "adresse",
        "diff_type": "update",
        "diff_payload": {
            "key": {"cle_interop_ban": "01004_0650_00029"},
            "new": {"numero": 30},
        },
        "status": DataDiffStatusEnum.pending.value,
    }
    values.update(overrides)
    return await DataDiffFactory.create(session=session, **values)


async def _nullify_payload(session: AsyncSession, diff_id: int) -> None:
    """Write a SQL NULL payload, the bare event shape of the pipeline.

    The ORM stores Python ``None`` as the JSON scalar ``null``, which the
    ``payload_objet`` CHECK refuses; the pipeline (COPY) writes SQL NULL.
    """
    await session.execute(
        text(
            "UPDATE data_diff SET diff_payload = NULL, changed_columns = NULL "
            "WHERE id = :id"
        ),
        {"id": diff_id},
    )
    # the row is already in the session's identity map: drop the stale state
    await session.commit()
    session.expire_all()


async def _run_rows(session: AsyncSession) -> list:
    await session.commit()
    return (
        (
            await session.execute(
                text("SELECT * FROM admin_task_run ORDER BY created_at, id")
            )
        )
        .mappings()
        .all()
    )


class TestStats:
    async def test_returns_the_queue_health(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        await _create_diff(integration_db_session, table_name="adresse")
        await _create_diff(
            integration_db_session,
            table_name="rnb",
            diff_payload={"key": {"rnb_id": "ZZTEST"}},
        )
        await _create_diff(
            integration_db_session,
            status=DataDiffStatusEnum.skipped.value,
            skip_reason="target_not_found",
        )
        await _create_diff(
            integration_db_session,
            status=DataDiffStatusEnum.processed.value,
            processed_at=datetime.now(UTC),
        )

        response = await admin_authenticated_async_client.get(build_api_url(STATS_URL))

        assert response.status_code == 200
        body = response.json()
        assert body["pending"] == 2
        assert body["skipped"] == 1
        assert body["processed"] == 1
        assert body["processing"] == 0
        assert body["pendingByTable"] == {"adresse": 1, "rnb": 1}
        assert body["oldestPendingAt"] is not None
        assert body["lastProcessedAt"] is not None

    async def test_an_empty_queue_is_all_zeros(
        self, admin_authenticated_async_client: AsyncClient
    ):
        response = await admin_authenticated_async_client.get(build_api_url(STATS_URL))

        assert response.status_code == 200
        body = response.json()
        assert body["pending"] == body["processing"] == body["skipped"] == 0
        assert body["oldestPendingAt"] is None
        assert body["lastProcessedAt"] is None
        assert body["pendingByTable"] == {}


class TestList:
    async def test_returns_the_newest_first_with_a_payload_preview(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        older = await _create_diff(integration_db_session)
        newer = await _create_diff(
            integration_db_session,
            diff_payload={"key": {"cle_interop_ban": "ZZTEST_long"}, "new": {"x": 1}},
            last_error="y" * 3_000,
        )

        response = await admin_authenticated_async_client.get(build_api_url(LIST_URL))

        assert response.status_code == 200
        items = response.json()["items"]
        assert [item["id"] for item in items[:2]] == [newer.id, older.id]
        assert items[0]["tableName"] == "adresse"
        assert items[0]["diffType"] == "update"
        assert items[0]["status"] == "pending"
        assert "ZZTEST_long" in items[0]["payloadPreview"]
        assert items[0]["lastError"].endswith("… [truncated]")

    async def test_a_long_payload_preview_is_truncated(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        await _create_diff(
            integration_db_session,
            diff_payload={
                "key": {"cle_interop_ban": "ZZTEST_long"},
                "new": {"nom_voie": "x" * 5_000},
            },
        )

        response = await admin_authenticated_async_client.get(build_api_url(LIST_URL))

        preview = response.json()["items"][0]["payloadPreview"]
        assert preview.endswith("… [truncated]")
        assert len(preview) == 1_000 + len("… [truncated]")
        assert "x" * 5_000 not in preview

    @pytest.mark.parametrize("limit", [1, 200])
    async def test_the_limit_bounds_are_accepted(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        limit,
    ):
        await _create_diff(integration_db_session)

        response = await admin_authenticated_async_client.get(
            build_api_url(LIST_URL), params={"limit": limit}
        )

        assert response.status_code == 200
        assert len(response.json()["items"]) == 1

    async def test_processed_rows_keep_their_payload_preview(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        """The payload is never pruned: a processed row stays diagnosable."""
        await _create_diff(
            integration_db_session,
            status=DataDiffStatusEnum.processed.value,
            processed_at=datetime.now(UTC),
        )

        response = await admin_authenticated_async_client.get(build_api_url(LIST_URL))

        item = response.json()["items"][0]
        assert item["status"] == "processed"
        assert "01004_0650_00029" in item["payloadPreview"]

    async def test_a_bare_event_has_no_payload_preview(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        """The pipeline may write an event without a payload: NULL stays NULL."""
        row = await _create_diff(integration_db_session)
        await _nullify_payload(integration_db_session, row.id)

        response = await admin_authenticated_async_client.get(build_api_url(LIST_URL))

        assert response.json()["items"][0]["payloadPreview"] is None

    async def test_filters_by_status_table_and_limit(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        await _create_diff(integration_db_session, table_name="adresse")
        await _create_diff(
            integration_db_session,
            table_name="adresse",
            status=DataDiffStatusEnum.skipped.value,
            skip_reason="target_not_found",
        )
        await _create_diff(
            integration_db_session,
            table_name="rnb",
            diff_payload={"key": {"rnb_id": "ZZTEST"}},
            status=DataDiffStatusEnum.skipped.value,
            skip_reason="target_not_found",
        )

        skipped = await admin_authenticated_async_client.get(
            build_api_url(LIST_URL), params={"status": "skipped"}
        )
        assert [item["tableName"] for item in skipped.json()["items"]] == [
            "rnb",
            "adresse",
        ]

        filtered = await admin_authenticated_async_client.get(
            build_api_url(LIST_URL),
            params={"status": "skipped", "tableName": "adresse", "limit": 1},
        )
        assert len(filtered.json()["items"]) == 1
        assert filtered.json()["items"][0]["tableName"] == "adresse"

    async def test_a_blank_table_filter_means_every_table(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        """An empty filter input (``?tableName=``) must not return an empty page."""
        await _create_diff(integration_db_session, table_name="adresse")
        await _create_diff(
            integration_db_session,
            table_name="rnb",
            diff_payload={"key": {"rnb_id": "ZZTEST"}},
        )

        response = await admin_authenticated_async_client.get(
            build_api_url(LIST_URL), params={"tableName": ""}
        )

        assert response.status_code == 200
        assert len(response.json()["items"]) == 2

    async def test_the_preview_keeps_accents_readable(
        self, admin_authenticated_async_client: AsyncClient, integration_db_session
    ):
        await _create_diff(
            integration_db_session,
            diff_payload={"new": {"nom_commune": "Saint-Étienne-du-Rouvray"}},
        )

        response = await admin_authenticated_async_client.get(build_api_url(LIST_URL))

        assert (
            "Saint-Étienne-du-Rouvray" in response.json()["items"][0]["payloadPreview"]
        )

    @pytest.mark.parametrize(
        "params",
        [{"status": "nope"}, {"limit": 0}, {"limit": 500}, {"limit": "abc"}],
    )
    async def test_rejects_invalid_filters(
        self, admin_authenticated_async_client: AsyncClient, params
    ):
        response = await admin_authenticated_async_client.get(
            build_api_url(LIST_URL), params=params
        )

        assert response.status_code == 422


class TestDrain:
    async def test_returns_202_and_shares_the_task_lock(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        user_token: dict,
        procrastinate_in_memory,
        drain_settings,
    ):
        """GIVEN an admin user and an enabled drain
        WHEN POST /admin/data-diff/external/drain is called
        THEN it returns 202 with a committed, attributed run row and a job
        holding the same queueing lock as the periodic task."""
        drain_settings()

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "queued"
        assert isinstance(body["jobId"], int)

        job = procrastinate_in_memory.jobs[body["jobId"]]
        assert job["queueing_lock"] == LOCK
        assert job["lock"] == LOCK
        assert job["args"] == {
            "run_id": body["runId"],
            "task_name": "drain_external_diffs",
            "params": {"dry_run": False},
        }

        rows = await _run_rows(integration_db_session)
        assert len(rows) == 1
        assert rows[0]["task_name"] == "drain_external_diffs"
        assert rows[0]["status"] == "queued"
        assert rows[0]["triggered_by_id"] == user_token["user"].id
        assert rows[0]["triggered_by_name"] == "Test User"
        assert rows[0]["procrastinate_job_id"] == body["jobId"]

    async def test_forwards_dry_run(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        drain_settings,
    ):
        drain_settings()

        response = await admin_authenticated_async_client.post(
            build_api_url(DRAIN_URL), params={"dryRun": True}
        )

        assert response.status_code == 202
        job = procrastinate_in_memory.jobs[response.json()["jobId"]]
        assert job["args"]["params"] == {"dry_run": True}

    async def test_409_when_already_queued(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        drain_settings()
        first = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))
        second = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert first.status_code == 202
        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1
        assert len(await _run_rows(integration_db_session)) == 1

    async def test_409_when_already_running(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        simulate_running_job,
        drain_settings,
    ):
        """The queueing lock alone only guards queued jobs."""
        drain_settings()
        first = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))
        assert first.status_code == 202
        simulate_running_job(first.json()["jobId"])

        second = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1

    async def test_409_when_disabled(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        drain_settings(enabled=False)

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 409
        assert "DATA_DIFF_EXTERNAL_ENABLED" in response.json()["detail"]
        assert procrastinate_in_memory.jobs == {}
        assert await _run_rows(integration_db_session) == []

    async def test_a_configured_drain_is_queued(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        """GIVEN the drain enabled
        WHEN it is triggered manually
        THEN it answers 202 and one run row is queued."""
        drain_settings()

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 202
        assert len(await _run_rows(integration_db_session)) == 1

    async def test_names_a_queued_periodic_job(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        """GIVEN the periodic task already queued a pass (no run row of its own)
        WHEN the manual drain is triggered
        THEN it is refused with the blocking job named."""
        from app.worker.tasks.admin_task import run_admin_task

        drain_settings()
        job_id = await run_admin_task.configure(
            queueing_lock=LOCK, lock=LOCK
        ).defer_async(run_id=str(uuid4()), task_name="drain_external_diffs")

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 409
        assert f"procrastinate job {job_id}, status: todo" in response.json()["detail"]
        assert await _run_rows(integration_db_session) == []


class TestDrainEdgeCases:
    async def test_a_stalled_doing_job_does_not_block_a_new_drain(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        """GIVEN a worker crash left a drain job stuck in ``doing`` (no live
        worker, no run row: the periodic shape)
        WHEN the manual drain is triggered
        THEN it is enqueued instead of being blocked forever."""
        from app.worker.tasks.admin_task import run_admin_task

        drain_settings()
        job_id = await run_admin_task.configure(
            queueing_lock=LOCK, lock=LOCK
        ).defer_async(run_id=str(uuid4()), task_name="drain_external_diffs")
        procrastinate_in_memory.jobs[job_id]["status"] = "doing"

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 202
        assert len(await _run_rows(integration_db_session)) == 1

    async def test_an_unexpected_defer_failure_leaves_no_run_row(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        drain_settings()
        task = MagicMock()
        task.configure.return_value.defer_async = AsyncMock(
            side_effect=RuntimeError("queue down")
        )
        with patch.object(admin_route, "run_admin_task", task):
            with pytest.raises(RuntimeError, match="queue down"):
                await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert await _run_rows(integration_db_session) == []

    async def test_a_lost_race_to_defer_leaves_no_run_row(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        """GIVEN a job holding the lock lands between the guard and the defer
        WHEN the manual drain is triggered
        THEN the orphan run row is dropped and the blocking job is named."""

        from procrastinate.exceptions import AlreadyEnqueued

        drain_settings()
        blocking_job_id = await admin_route.run_admin_task.configure(
            queueing_lock=LOCK, lock=LOCK
        ).defer_async(run_id=str(uuid4()), task_name="drain_external_diffs")

        task = MagicMock()
        task.configure.return_value.defer_async = AsyncMock(side_effect=AlreadyEnqueued)
        with patch.object(admin_route, "run_admin_task", task):
            response = await admin_authenticated_async_client.post(
                build_api_url(DRAIN_URL)
            )

        assert response.status_code == 409
        assert (
            f"procrastinate job {blocking_job_id}, status: todo"
            in response.json()["detail"]
        )
        assert await _run_rows(integration_db_session) == []

    async def test_conflicting_dry_run_spellings_are_refused(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session,
        procrastinate_in_memory,
        drain_settings,
    ):
        """Two spellings, two answers: refuse instead of picking one silently."""
        drain_settings()

        response = await admin_authenticated_async_client.post(
            f"{build_api_url(DRAIN_URL)}?dryRun=true&dry_run=false"
        )

        assert response.status_code == 422
        assert procrastinate_in_memory.jobs == {}
        assert await _run_rows(integration_db_session) == []

    async def test_snake_case_dry_run_is_honoured(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        drain_settings,
    ):
        """The runbook of the handoff document spells it ``dry_run``."""
        drain_settings()

        response = await admin_authenticated_async_client.post(
            f"{build_api_url(DRAIN_URL)}?dry_run=true"
        )

        assert response.status_code == 202
        job = procrastinate_in_memory.jobs[response.json()["jobId"]]
        assert job["args"]["params"] == {"dry_run": True}


class TestAuthorisation:
    @pytest.mark.parametrize("method,url", [("get", STATS_URL), ("get", LIST_URL)])
    async def test_read_endpoints_require_administration_access(
        self, authenticated_async_client: AsyncClient, method, url
    ):
        """A regular authenticated user has no access to the admin module."""
        response = await getattr(authenticated_async_client, method)(build_api_url(url))

        assert response.status_code == 403

    async def test_drain_requires_administration_access(
        self, authenticated_async_client: AsyncClient, drain_settings
    ):
        drain_settings()

        response = await authenticated_async_client.post(build_api_url(DRAIN_URL))

        assert response.status_code == 403

    async def test_endpoints_reject_anonymous_callers(
        self, async_integration_client: AsyncClient
    ):
        async_integration_client.headers.pop("Authorization", None)

        stats = await async_integration_client.get(build_api_url(STATS_URL))
        listing = await async_integration_client.get(build_api_url(LIST_URL))
        drain = await async_integration_client.post(build_api_url(DRAIN_URL))

        assert stats.status_code == 401
        assert listing.status_code == 401
        assert drain.status_code == 401


class TestSchemasAreReused:
    async def test_the_response_models_are_the_data_diff_schemas(
        self, admin_authenticated_async_client: AsyncClient
    ):
        """The endpoints expose ``app.schemas.data_diff.queue`` as-is."""
        response = await admin_authenticated_async_client.get(build_api_url(STATS_URL))

        assert set(response.json()) == {
            "pending",
            "processing",
            "processed",
            "skipped",
            "oldestPendingAt",
            "lastProcessedAt",
            "pendingByTable",
        }

    async def test_a_run_id_is_a_uuid(
        self,
        admin_authenticated_async_client: AsyncClient,
        procrastinate_in_memory,
        drain_settings,
    ):
        drain_settings()

        response = await admin_authenticated_async_client.post(build_api_url(DRAIN_URL))

        UUID(response.json()["runId"])  # raises if not a UUID
