"""Unit tests for the admin data-diff routes.

The real application is used (its ``BaseError`` handlers are what turn a
refused permission into a 403), with the auth and DB dependencies stubbed and
the service layer, the Procrastinate task and the running-job guard replaced:
these tests pin the route contract (status codes, filters, defer wiring)
without a database.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from app.controllers.dependencies.authorization import current_user_dependency
from app.controllers.v1.routes import admin as admin_route
from app.enums.data_diff import DataDiffStatusEnum
from app.enums.role import RoleEnum
from app.schemas.data_diff.queue import (
    DataDiffListResponse,
    DataDiffResponse,
    DataDiffStatsResponse,
)
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse

from tests.utils import build_api_url


STATS_URL = build_api_url("admin/data-diff/stats")
LIST_URL = build_api_url("admin/data-diff")
DRAIN_URL = build_api_url("admin/data-diff/external/drain")


def _user(role: RoleEnum | None = None) -> UserResponse:
    """An authenticated user.

    ``role=None`` is a user holding no global role at all (OP-scoped roles
    never match a global check): what the admin module must refuse.
    """
    return UserResponse(
        id=uuid4(),
        email="user@example.com",
        prenom="Test",
        nom="User",
        active=True,
        pending=False,
        roles={} if role is None else {"global": UserRoleDetailResponse(role=role)},
    )


async def _create_run(db, task_name: str, **kwargs) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), status="queued")


@pytest.fixture
def make_client(app: FastAPI):
    """Return an async client for the real app, with auth and DB stubbed.

    The real app matters here: the ``BaseError`` handlers are what turn
    ``InsufficientPermissionsError`` into a 403.
    """

    def _make(user: UserResponse | None, session: AsyncMock | None = None):
        app.dependency_overrides[current_user_dependency] = lambda: user
        app.dependency_overrides[admin_route.get_db] = lambda: (
            session if session is not None else AsyncMock()
        )
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    yield _make
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _data_diff_services(monkeypatch) -> SimpleNamespace:
    """Stub the two queue-read helpers (no database in unit tests)."""
    stubs = SimpleNamespace(
        collect_stats=AsyncMock(
            return_value=DataDiffStatsResponse(
                pending=0, processing=0, processed=0, skipped=0
            )
        ),
        get_diffs=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        admin_route.data_diff_queue_service, "collect_stats", stubs.collect_stats
    )
    monkeypatch.setattr(
        admin_route.data_diff_queue_service, "get_diffs", stubs.get_diffs
    )
    return stubs


@pytest.fixture
def enabled(monkeypatch):
    """Enable the drain (disabled by default) and return the settings stub."""

    def _apply(*, enabled: bool = True) -> SimpleNamespace:
        settings = SimpleNamespace(data_diff_external_enabled=enabled)
        monkeypatch.setattr(
            admin_route, "get_rnb_referentiel_settings", lambda: settings
        )
        return settings

    return _apply


class TestAccess:
    @pytest.mark.parametrize("method,url", [("get", STATS_URL), ("get", LIST_URL)])
    async def test_reads_need_a_global_administration_role(
        self, method, url, make_client
    ):
        """An authenticated user without a global administration role: 403."""
        async with make_client(_user()) as client:
            response = await getattr(client, method)(url)

        assert response.status_code == 403

    async def test_the_drain_needs_a_global_administration_role(
        self, enabled, make_client
    ):
        enabled()
        async with make_client(_user()) as client:
            response = await client.post(DRAIN_URL)

        assert response.status_code == 403

    async def test_an_admin_has_access(self, enabled, make_client):
        enabled()
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(STATS_URL)

        assert response.status_code == 200


class TestStatsRoute:
    async def test_returns_the_schema_camel_case(self, monkeypatch, make_client):
        stats = DataDiffStatsResponse(pending=3, processing=1, processed=2, skipped=4)
        monkeypatch.setattr(
            admin_route.data_diff_queue_service,
            "collect_stats",
            AsyncMock(return_value=stats),
        )
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(STATS_URL)

        assert response.status_code == 200
        assert response.json() == {
            "pending": 3,
            "processing": 1,
            "processed": 2,
            "skipped": 4,
            "oldestPendingAt": None,
            "lastProcessedAt": None,
            "pendingByTable": {},
        }


class TestListRoute:
    def _row(self, **overrides) -> DataDiffResponse:
        values = {
            "id": 1,
            "diff_id": uuid4(),
            "batch_id": datetime.now(UTC),
            "table_name": "adresse",
            "diff_type": "update",
            "status": DataDiffStatusEnum.pending,
            "created_at": datetime.now(UTC),
        }
        values.update(overrides)
        return DataDiffResponse.model_validate(values)

    async def test_forwards_the_filters_to_the_service(self, monkeypatch, make_client):
        get_diffs = AsyncMock(return_value=[self._row()])
        monkeypatch.setattr(admin_route.data_diff_queue_service, "get_diffs", get_diffs)
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(
                LIST_URL,
                params={"status": "skipped", "tableName": "adresse", "limit": 7},
            )

        assert response.status_code == 200
        assert len(response.json()["items"]) == 1
        get_diffs.assert_awaited_once()
        assert get_diffs.await_args.kwargs == {
            "status": DataDiffStatusEnum.skipped,
            "table_name": "adresse",
            "limit": 7,
        }

    async def test_defaults_are_applied(self, monkeypatch, make_client):
        get_diffs = AsyncMock(return_value=[])
        monkeypatch.setattr(admin_route.data_diff_queue_service, "get_diffs", get_diffs)
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(LIST_URL)

        assert response.status_code == 200
        assert get_diffs.await_args.kwargs == {
            "status": None,
            "table_name": None,
            "limit": 50,
        }

    @pytest.mark.parametrize(
        "params", [{"status": "nope"}, {"limit": 0}, {"limit": 500}]
    )
    async def test_invalid_filters_are_rejected_before_the_service(
        self, monkeypatch, params, make_client
    ):
        get_diffs = AsyncMock(return_value=[])
        monkeypatch.setattr(admin_route.data_diff_queue_service, "get_diffs", get_diffs)
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(LIST_URL, params=params)

        assert response.status_code == 422
        get_diffs.assert_not_awaited()


class TestDrainRoute:
    @pytest.fixture(autouse=True)
    def _stubs(self, monkeypatch):
        """Stub everything the drain touches outside the route itself."""
        self.session = AsyncMock()
        self.session.delete = AsyncMock()
        self.create_run = AsyncMock(side_effect=_create_run)
        self.find_blocking_job = AsyncMock(return_value=None)
        self.defer_async = AsyncMock(return_value=42)
        task = MagicMock()
        task.configure.return_value = SimpleNamespace(defer_async=self.defer_async)
        monkeypatch.setattr(
            admin_route.admin_task_service, "create_task_run", self.create_run
        )
        monkeypatch.setattr(
            admin_route.worker_job_service, "find_blocking_job", self.find_blocking_job
        )
        monkeypatch.setattr(admin_route, "run_admin_task", task)
        self.task = task

    async def test_defers_with_the_shared_lock_and_dry_run(
        self, enabled, monkeypatch, make_client
    ):
        enabled()
        async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
            response = await client.post(DRAIN_URL, params={"dryRun": True})

        assert response.status_code == 202
        body = response.json()
        assert body["jobId"] == 42
        assert body["status"] == "queued"
        self.task.configure.assert_called_once_with(
            queueing_lock="data-diff-external", lock="data-diff-external"
        )
        assert self.defer_async.await_args.kwargs == {
            "run_id": body["runId"],
            "task_name": "drain_external_diffs",
            "params": {"dry_run": True},
        }
        # the run row is committed before the defer, and linked to the job
        assert self.session.commit.await_count == 2
        assert self.create_run.await_args.args[1] == "drain_external_diffs"

    async def test_dry_run_defaults_to_false(self, enabled, make_client):
        enabled()
        async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
            await client.post(DRAIN_URL)

        assert self.defer_async.await_args.kwargs["params"] == {"dry_run": False}

    async def test_409_when_the_drain_is_disabled(self, enabled, make_client):
        enabled(enabled=False)
        async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
            response = await client.post(DRAIN_URL)

        assert response.status_code == 409
        assert "DATA_DIFF_EXTERNAL_ENABLED" in response.json()["detail"]
        self.create_run.assert_not_awaited()
        self.defer_async.assert_not_awaited()
        # the kill switch is checked before the lock: the disabled path never
        # pays for a Procrastinate lookup
        self.find_blocking_job.assert_not_awaited()

    async def test_409_when_a_drain_is_running_or_queued(self, enabled, make_client):
        enabled()
        blocking = SimpleNamespace(id=7, status="doing")
        self.find_blocking_job.return_value = blocking
        async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
            response = await client.post(DRAIN_URL)

        assert response.status_code == 409
        assert "procrastinate job 7, status: doing" in response.json()["detail"]
        self.create_run.assert_not_awaited()

    async def test_a_lost_race_to_defer_drops_the_run_row(self, enabled, make_client):
        """``AlreadyEnqueued`` between the guard and the defer: 409 and no
        orphan run row."""
        from procrastinate.exceptions import AlreadyEnqueued

        enabled()
        self.defer_async.side_effect = AlreadyEnqueued
        # free at the guard, held by the job that won the race at the fallback
        self.find_blocking_job.side_effect = [
            None,
            SimpleNamespace(id=9, status="todo"),
        ]
        async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
            response = await client.post(DRAIN_URL)

        assert response.status_code == 409
        assert "procrastinate job 9, status: todo" in response.json()["detail"]
        self.session.delete.assert_awaited_once()

    async def test_an_unexpected_defer_failure_drops_the_run_row(
        self, enabled, make_client
    ):
        enabled()
        self.defer_async.side_effect = RuntimeError("queue down")

        # the ASGI transport re-raises server errors (like the repo's other
        # tests): what matters is that the orphan row is dropped on the way out
        with pytest.raises(RuntimeError, match="queue down"):
            async with make_client(_user(RoleEnum.ipper_admin), self.session) as client:
                await client.post(DRAIN_URL)

        self.session.delete.assert_awaited_once()


class TestRunRowAttribution:
    async def test_the_triggering_user_is_recorded(
        self, enabled, monkeypatch, make_client
    ):
        enabled()
        session = AsyncMock()
        create_run = AsyncMock(side_effect=_create_run)
        monkeypatch.setattr(
            admin_route.admin_task_service, "create_task_run", create_run
        )
        task = MagicMock()
        task.configure.return_value = SimpleNamespace(
            defer_async=AsyncMock(return_value=1)
        )
        monkeypatch.setattr(admin_route, "run_admin_task", task)
        monkeypatch.setattr(
            admin_route.worker_job_service,
            "find_blocking_job",
            AsyncMock(return_value=None),
        )
        user = _user(RoleEnum.ipper_admin)

        async with make_client(user, session) as client:
            await client.post(DRAIN_URL)

        assert create_run.await_args.kwargs == {
            "triggered_by_id": user.id,
            "triggered_by_name": "Test User",
        }


class TestListResponseSchema:
    async def test_the_list_wraps_the_queue_schema(self, monkeypatch, make_client):
        monkeypatch.setattr(
            admin_route.data_diff_queue_service,
            "get_diffs",
            AsyncMock(return_value=[]),
        )
        async with make_client(_user(RoleEnum.ipper_admin)) as client:
            response = await client.get(LIST_URL)

        assert response.status_code == 200
        assert response.json() == {"items": []}
        assert set(DataDiffListResponse.model_fields) == {"items"}


class TestDrainDryRunName:
    """The runbook spells it ``dry_run``, the API convention ``dryRun``.

    Both must mean a dry run: a silently ignored ``dry_run=true`` would write
    to the referentiels instead of validating the backlog.
    """

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("dryRun=true", True),
            ("dry_run=true", True),
            ("dryRun=false", False),
            ("", False),
        ],
    )
    async def test_both_spellings_are_honoured(
        self, enabled, make_client, query, expected
    ):
        enabled()
        session = AsyncMock()
        defer_async = AsyncMock(return_value=1)
        task = MagicMock()
        task.configure.return_value = SimpleNamespace(defer_async=defer_async)
        with (
            patch.object(admin_route, "run_admin_task", task),
            patch.object(
                admin_route.admin_task_service, "create_task_run", _create_run
            ),
            patch.object(
                admin_route.worker_job_service,
                "find_blocking_job",
                AsyncMock(return_value=None),
            ),
        ):
            async with make_client(_user(RoleEnum.ipper_admin), session) as client:
                response = await client.post(f"{DRAIN_URL}?{query}")

        assert response.status_code == 202
        assert defer_async.await_args.kwargs["params"] == {"dry_run": expected}

    @pytest.mark.parametrize("query", ["dryRun=notabool", "dry_run=notabool"])
    async def test_a_non_boolean_is_refused(self, enabled, make_client, query):
        enabled()
        create_run = AsyncMock(side_effect=_create_run)
        with patch.object(
            admin_route.admin_task_service, "create_task_run", create_run
        ):
            async with make_client(_user(RoleEnum.ipper_admin)) as client:
                response = await client.post(f"{DRAIN_URL}?{query}")

        assert response.status_code == 422
        create_run.assert_not_awaited()
