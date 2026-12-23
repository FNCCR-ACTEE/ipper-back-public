"""Unit tests for the periodic address referentiel synchronization tasks.

Registration (queue, shared lock, crons, retry policy) is asserted on the real
``procrastinate_app``: a task that is not registered — or registered without
the shared lock — would silently never run, or run twice.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import zlib

import httpx
from procrastinate import RetryStrategy
import pytest

from app.core.settings import get_rnb_referentiel_settings
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncEnvironmentError,
    ReferentielSyncSourceError,
    ReferentielSyncTransientError,
    ReferentielWriteTransientError,
)
from app.worker.app import procrastinate_app
import app.worker.tasks.referentiel_adresse_sync as task_module
from app.worker.tasks.referentiel_adresse_sync import (
    REFERENTIEL_ADRESSE_SYNC_LOCK,
    REFERENTIEL_ADRESSE_SYNC_QUEUE,
    REFERENTIEL_ADRESSE_SYNC_RETRY,
    sync_referentiel_adresse_bdnb_periodic,
    sync_referentiel_adresse_periodic,
)


BAN_TASK = "app.worker.tasks.referentiel_adresse_sync.sync_referentiel_adresse_periodic"
BDNB_TASK = (
    "app.worker.tasks.referentiel_adresse_sync.sync_referentiel_adresse_bdnb_periodic"
)


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _run_row():
    return SimpleNamespace(
        id=uuid4(),
        status=WorkerJobStatusEnum.queued.value,
        result=None,
        error=None,
        started_at=None,
        finished_at=None,
    )


def _settings(**overrides) -> SimpleNamespace:
    values = {"ban_sync_enabled": True, "bdnb_sync_enabled": True}
    values.update(overrides)
    return SimpleNamespace(**values)


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://files.test/archive.tar.gz")
    return httpx.HTTPStatusError(
        f"the server answered {status_code}",
        request=request,
        response=httpx.Response(status_code, request=request),
    )


class TestRegistration:
    def test_the_module_is_imported_by_the_worker(self):
        """GIVEN the Procrastinate app
        WHEN its import paths are read
        THEN the address sync module is imported: its periodic tasks are
        registered when the worker starts."""
        assert "app.worker.tasks.referentiel_adresse_sync" in (
            procrastinate_app.import_paths
        )

    def test_both_tasks_are_registered_on_the_shared_queue(self):
        """GIVEN the two address sync tasks
        WHEN their registrations are read
        THEN both run on the ``referentiel-adresse-sync`` queue."""
        for name in (BAN_TASK, BDNB_TASK):
            assert procrastinate_app.tasks[name].queue == (
                REFERENTIEL_ADRESSE_SYNC_QUEUE
            )

    def test_the_ban_periodic_uses_its_cron_and_both_locks(self):
        """GIVEN the BAN periodic task
        WHEN its periodic registration is read
        THEN it is scheduled on ``BAN_SYNC_CRON``, under the execution and
        queueing locks."""
        periodic = procrastinate_app.periodic_registry.periodic_tasks[(BAN_TASK, "")]
        assert periodic.cron == get_rnb_referentiel_settings().ban_sync_cron
        assert periodic.configure_kwargs == {
            "lock": REFERENTIEL_ADRESSE_SYNC_LOCK,
            "queueing_lock": REFERENTIEL_ADRESSE_SYNC_LOCK,
        }

    def test_the_bdnb_periodic_uses_its_cron_and_both_locks(self):
        """GIVEN the BDNB periodic task
        WHEN its periodic registration is read
        THEN it is scheduled on ``BDNB_SYNC_CRON``, under the execution and
        queueing locks."""
        periodic = procrastinate_app.periodic_registry.periodic_tasks[(BDNB_TASK, "")]
        assert periodic.cron == get_rnb_referentiel_settings().bdnb_sync_cron
        assert periodic.configure_kwargs == {
            "lock": REFERENTIEL_ADRESSE_SYNC_LOCK,
            "queueing_lock": REFERENTIEL_ADRESSE_SYNC_LOCK,
        }

    def test_both_periodic_tasks_share_the_same_lock(self):
        """GIVEN the two periodic registrations
        WHEN their locks are compared
        THEN they hold the same execution and queueing lock: the BAN merge
        reads the BDNB table, so the two passes never overlap."""
        ban = procrastinate_app.periodic_registry.periodic_tasks[(BAN_TASK, "")]
        bdnb = procrastinate_app.periodic_registry.periodic_tasks[(BDNB_TASK, "")]

        assert ban.configure_kwargs["lock"] == bdnb.configure_kwargs["lock"]
        assert (
            ban.configure_kwargs["queueing_lock"]
            == bdnb.configure_kwargs["queueing_lock"]
        )
        assert ban.configure_kwargs["lock"] == ban.configure_kwargs["queueing_lock"]

    def test_the_retry_policy_retries_only_transient_failures(self):
        """GIVEN the retry strategy of the two tasks
        WHEN its budget and its exception list are read
        THEN it retries a transport failure, a corrupt compression stream, a
        transient write error and a 5xx or 429 refusal of the source — three
        retries ten minutes apart."""
        assert isinstance(REFERENTIEL_ADRESSE_SYNC_RETRY, RetryStrategy)
        assert REFERENTIEL_ADRESSE_SYNC_RETRY.max_attempts == 3
        assert REFERENTIEL_ADRESSE_SYNC_RETRY.wait == 600
        assert REFERENTIEL_ADRESSE_SYNC_RETRY.retry_exceptions == [
            httpx.TransportError,
            zlib.error,
            ReferentielWriteTransientError,
            ReferentielSyncTransientError,
        ]

    def test_circuit_breaker_and_configuration_failures_are_not_retried(self):
        """GIVEN a circuit breaker, a configuration refusal or an unusable
        source
        WHEN the retry exception list is read
        THEN none of them is in it: another attempt would read the same file
        or fail on the same configuration."""
        for error in (
            ReferentielSyncCircuitBreakerError,
            ReferentielSyncEnvironmentError,
            ReferentielSyncSourceError,
        ):
            assert error not in REFERENTIEL_ADRESSE_SYNC_RETRY.retry_exceptions


class TestBanPeriodic:
    async def test_disabled_sync_is_a_no_op_without_a_task_run(self):
        """GIVEN BAN_SYNC_ENABLED=false
        WHEN the periodic task runs
        THEN it returns at once and records no admin task run."""
        settings = _settings(ban_sync_enabled=False)
        with (
            patch.object(
                task_module, "get_rnb_referentiel_settings", return_value=settings
            ),
            patch.object(
                task_module.admin_task_service, "create_task_run", AsyncMock()
            ) as create,
        ):
            result = await sync_referentiel_adresse_periodic(timestamp=1)

        assert result == {"enabled": False}
        create.assert_not_awaited()

    async def test_enabled_run_records_a_succeeded_task_run(self):
        """GIVEN an enabled sync
        WHEN the periodic task runs
        THEN the service is called on a worker session and its result is
        stored on a succeeded admin task run with no triggering user."""
        session = AsyncMock()
        run = _run_row()
        service_result = {
            "enabled": True,
            "etag": '"v1"',
            "inserted": 2,
            "updated": 0,
            "deleted": 0,
        }

        with (
            patch.object(
                task_module,
                "get_rnb_referentiel_settings",
                return_value=_settings(),
            ),
            patch.object(
                task_module,
                "require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ) as create,
            patch.object(
                task_module.admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.referentiel_adresse_sync_service,
                "sync_referentiel_adresse",
                AsyncMock(return_value=service_result),
            ) as service,
        ):
            result = await sync_referentiel_adresse_periodic(timestamp=1)

        assert result == service_result
        service.assert_awaited_once_with(session)
        create.assert_awaited_once_with(session, "sync_referentiel_adresse")
        assert run.status == WorkerJobStatusEnum.succeeded.value
        assert run.result == service_result
        assert run.error is None
        assert run.started_at is not None
        assert run.finished_at is not None

    async def test_failure_is_recorded_as_failed_and_re_raised(self):
        """GIVEN the merge raises a circuit-breaker error
        WHEN the periodic task runs
        THEN the run is marked failed with the error and the failure
        propagates (not retried: the breaker is not in the retry list)."""
        session = AsyncMock()
        run = _run_row()
        error = ReferentielSyncCircuitBreakerError("under the floor")

        with (
            patch.object(
                task_module,
                "get_rnb_referentiel_settings",
                return_value=_settings(),
            ),
            patch.object(
                task_module,
                "require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.referentiel_adresse_sync_service,
                "sync_referentiel_adresse",
                AsyncMock(side_effect=error),
            ),
        ):
            try:
                await sync_referentiel_adresse_periodic(timestamp=1)
            except ReferentielSyncCircuitBreakerError as exc:
                assert exc is error
            else:  # pragma: no cover - the assertion below is the real check
                raise AssertionError("the failure must be re-raised")

        session.rollback.assert_awaited_once()
        assert run.status == WorkerJobStatusEnum.failed.value
        assert run.error == "under the floor"
        assert run.result is None
        assert run.finished_at is not None

    async def test_transient_failure_propagates_so_procrastinate_retries(self):
        """GIVEN the merge fails on a transport error
        WHEN the periodic task runs
        THEN the error propagates unchanged: the retry policy lists
        ``httpx.TransportError`` and Procrastinate retries the job."""
        session = AsyncMock()
        run = _run_row()
        error = httpx.ConnectError("connection reset")

        with (
            patch.object(
                task_module,
                "get_rnb_referentiel_settings",
                return_value=_settings(),
            ),
            patch.object(
                task_module,
                "require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.referentiel_adresse_sync_service,
                "sync_referentiel_adresse",
                AsyncMock(side_effect=error),
            ),
        ):
            try:
                await sync_referentiel_adresse_periodic(timestamp=1)
            except httpx.ConnectError as exc:
                assert exc is error
            else:  # pragma: no cover
                raise AssertionError("the transient failure must be re-raised")


class TestBdnbPeriodic:
    async def test_disabled_sync_is_a_no_op_without_a_task_run(self):
        """GIVEN BDNB_SYNC_ENABLED=false
        WHEN the periodic task runs
        THEN it returns at once and records no admin task run."""
        settings = _settings(bdnb_sync_enabled=False)
        with (
            patch.object(
                task_module, "get_rnb_referentiel_settings", return_value=settings
            ),
            patch.object(
                task_module.admin_task_service, "create_task_run", AsyncMock()
            ) as create,
        ):
            result = await sync_referentiel_adresse_bdnb_periodic(timestamp=1)

        assert result == {"enabled": False}
        create.assert_not_awaited()

    async def test_enabled_run_records_a_succeeded_task_run(self):
        """GIVEN an enabled reload
        WHEN the periodic task runs
        THEN the service is called on a worker session and its result is
        stored on a succeeded admin task run with no triggering user."""
        session = AsyncMock()
        run = _run_row()
        service_result = {
            "etag": '"bdnb-v1"',
            "rows_loaded": 10,
            "skipped_unchanged_etag": False,
        }
        with (
            patch.object(
                task_module,
                "get_rnb_referentiel_settings",
                return_value=_settings(),
            ),
            patch.object(
                task_module,
                "require_session_factory",
                return_value=_session_factory(session),
            ),
            patch.object(
                task_module.admin_task_service,
                "create_task_run",
                AsyncMock(return_value=run),
            ) as create,
            patch.object(
                task_module.admin_task_service,
                "get_task_run",
                AsyncMock(return_value=run),
            ),
            patch.object(
                task_module.bdnb_adresse_service,
                "sync_bdnb_adresse",
                AsyncMock(return_value=service_result),
            ) as service,
        ):
            result = await sync_referentiel_adresse_bdnb_periodic(timestamp=1)

        assert result == service_result
        service.assert_awaited_once_with(session)
        create.assert_awaited_once_with(session, "sync_referentiel_adresse_bdnb")
        assert run.status == WorkerJobStatusEnum.succeeded.value
        assert run.result == service_result


async def _run_ban_periodic_with(service_error: BaseException, run) -> None:
    """Run the BAN periodic task with its service raising ``service_error``."""
    session = AsyncMock()
    with (
        patch.object(
            task_module, "get_rnb_referentiel_settings", return_value=_settings()
        ),
        patch.object(
            task_module,
            "require_session_factory",
            return_value=_session_factory(session),
        ),
        patch.object(
            task_module.admin_task_service,
            "create_task_run",
            AsyncMock(return_value=run),
        ),
        patch.object(
            task_module.admin_task_service,
            "get_task_run",
            AsyncMock(return_value=run),
        ),
        patch.object(
            task_module.referentiel_adresse_sync_service,
            "sync_referentiel_adresse",
            AsyncMock(side_effect=service_error),
        ),
    ):
        await sync_referentiel_adresse_periodic(timestamp=1)


class TestTransientHttpStatus:
    @pytest.mark.parametrize("status_code", [429, 500, 502, 503])
    async def test_a_5xx_or_a_429_is_raised_as_a_transient_error(self, status_code):
        """GIVEN the source server answers with a 5xx or a 429
        WHEN the periodic task runs
        THEN the refusal propagates as a ``ReferentielSyncTransientError``,
        which the retry policy retries, while the run row keeps the message
        of the status error."""
        run = _run_row()
        with pytest.raises(ReferentielSyncTransientError) as caught:
            await _run_ban_periodic_with(_http_status_error(status_code), run)

        assert str(caught.value) == f"the server answered {status_code}"
        assert run.status == WorkerJobStatusEnum.failed.value
        assert run.error == f"the server answered {status_code}"

    @pytest.mark.parametrize("status_code", [403, 404, 410])
    async def test_another_status_stays_a_status_error(self, status_code):
        """GIVEN the source server answers with a status that would fail again
        WHEN the periodic task runs
        THEN the ``httpx.HTTPStatusError`` propagates unchanged: the retry
        policy does not list it and the job fails at once."""
        with pytest.raises(httpx.HTTPStatusError) as caught:
            await _run_ban_periodic_with(_http_status_error(status_code), _run_row())

        assert caught.value.response.status_code == status_code
