"""Unit tests for the Enedis distributor verification Procrastinate tasks."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.models.pdl import PDLElectricite, PDLGazNaturel
from app.services.pdl_enedis import PDLVerificationOutcome
from app.worker.tasks.enedis_verify import (
    verify_enedis_daily,
    verify_enedis_op,
    verify_enedis_pdl,
)


_SESSION_FACTORY_PATH = "app.worker.tasks.enedis_verify.require_session_factory"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _session_loading(pdl):
    """Session whose polymorphic ``select(PDL)`` resolves to ``pdl``."""
    session = AsyncMock()
    session.execute.return_value = MagicMock(
        scalar_one_or_none=MagicMock(return_value=pdl)
    )
    return session


class TestVerifyEnedisPdl:
    async def test_skips_when_pdl_not_found(self):
        session = _session_loading(None)
        pdl_id = str(uuid.uuid4())

        with (
            patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
            patch(
                "app.services.pdl_enedis.verify_pdl_distributor", AsyncMock()
            ) as verify,
        ):
            result = await verify_enedis_pdl(pdl_id=pdl_id)

        assert result == {"pdl_id": pdl_id, "status": "skipped_pdl_not_found"}
        verify.assert_not_awaited()

    async def test_skips_non_electricity_pdl(self):
        session = _session_loading(PDLGazNaturel(id=uuid.uuid4()))
        pdl_id = str(uuid.uuid4())

        with (
            patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
            patch(
                "app.services.pdl_enedis.verify_pdl_distributor", AsyncMock()
            ) as verify,
        ):
            result = await verify_enedis_pdl(pdl_id=pdl_id)

        assert result == {"pdl_id": pdl_id, "status": "skipped_not_electricite"}
        verify.assert_not_awaited()

    async def test_delegates_to_service_and_returns_outcome(self):
        pdl = PDLElectricite(id=uuid.uuid4(), op_id="123456789")
        session = _session_loading(pdl)
        outcome = PDLVerificationOutcome(
            status="verified", consent_given=True, code="SGT200", est_communicant=True
        )

        with (
            patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
            patch(
                "app.services.pdl_enedis.verify_pdl_distributor",
                AsyncMock(return_value=outcome),
            ) as verify,
        ):
            result = await verify_enedis_pdl(pdl_id=str(pdl.id))

        verify.assert_awaited_once_with(session, pdl)
        assert result == {"pdl_id": str(pdl.id), **outcome.as_dict()}


class TestVerifyEnedisOp:
    async def test_fans_out_with_stagger(self):
        session = AsyncMock()
        p1, p2 = uuid.uuid4(), uuid.uuid4()
        defer = AsyncMock(side_effect=[True, False])

        with (
            patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
            patch(
                "app.services.enedis_sync.list_prm_electricity_pdl_ids",
                AsyncMock(return_value=[(p1, "123456789"), (p2, "123456789")]),
            ) as list_ids,
            patch("app.services.enedis_sync.defer_pdl_verification", defer),
            patch(
                "app.worker.tasks.enedis_verify.get_enedis_sge_settings",
                return_value=SimpleNamespace(sync_defer_spacing_seconds=5),
            ),
        ):
            result = await verify_enedis_op(op_id="123456789")

        # A consent changes what SGE answers (meter block), so every PRM PDL
        # of the OP is re-verified, already-verified ones included.
        list_ids.assert_awaited_once_with(
            session, op_id="123456789", only_unverified=False
        )
        defer.assert_any_await(p1, "123456789", schedule_in_seconds=0)
        defer.assert_any_await(p2, "123456789", schedule_in_seconds=5)
        assert result == {
            "op_id": "123456789",
            "status": "fanned_out",
            "deferred": 1,
        }


class TestRetryPolicy:
    @staticmethod
    def _decision(exception: Exception, attempts: int = 1):
        job = MagicMock(attempts=attempts)
        return verify_enedis_pdl.retry_strategy.get_retry_decision(
            exception=exception, job=job
        )

    def test_transient_errors_are_retried(self):
        assert self._decision(EnedisSgeTimeoutError()) is not None
        assert self._decision(EnedisSgeApiError("proxy unreachable")) is not None

    def test_functional_error_is_not_retried(self):
        assert self._decision(EnedisSgePointNotFoundError("12345678901234")) is None

    def test_exhausted_attempts_not_retried(self):
        assert self._decision(EnedisSgeTimeoutError(), attempts=3) is None


class TestVerifyEnedisDaily:
    def test_is_registered_as_periodic_with_verify_cron(self):
        """GIVEN the worker registry
        WHEN the Enedis task modules are imported
        THEN the daily verification sweep is scheduled on ``verify_cron``
        (a task without the periodic registration never runs on its own)."""
        from app.core.settings import get_enedis_sge_settings
        from app.worker.app import procrastinate_app

        registered = {
            task_name: periodic_task.cron
            for (task_name, _), periodic_task in (
                procrastinate_app.periodic_registry.periodic_tasks.items()
            )
        }

        assert registered.get(verify_enedis_daily.name) == (
            get_enedis_sge_settings().verify_cron
        )

    async def test_runs_shared_sweep_and_wraps_result(self):
        """GIVEN the daily periodic verification task
        WHEN it runs with the sync enabled
        THEN it delegates to the shared (non-forced) sweep and wraps its result."""
        session = AsyncMock()
        sweep_result = {
            "total_ops": 2,
            "total_pdls": 3,
            "deferred": 3,
            "skipped_verified": 7,
        }
        sweep = AsyncMock(return_value=sweep_result)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
            patch("app.services.enedis_sync.verify_all_electricity_pdls", sweep),
            patch(
                "app.worker.tasks.enedis_verify.get_enedis_sge_settings",
                return_value=SimpleNamespace(sync_enabled=True),
            ),
        ):
            result = await verify_enedis_daily(timestamp=1750000000)

        sweep.assert_awaited_once_with(session)
        assert result == {"status": "fanned_out", **sweep_result}

    async def test_skips_when_sync_disabled(self):
        sweep = AsyncMock()

        with (
            patch("app.services.enedis_sync.verify_all_electricity_pdls", sweep),
            patch(
                "app.worker.tasks.enedis_verify.get_enedis_sge_settings",
                return_value=SimpleNamespace(sync_enabled=False),
            ),
        ):
            result = await verify_enedis_daily(timestamp=1750000000)

        sweep.assert_not_awaited()
        assert result == {"status": "skipped_sync_disabled"}
