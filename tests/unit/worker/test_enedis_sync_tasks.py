"""Unit tests for the consent-driven Enedis sync Procrastinate tasks."""

from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from procrastinate.exceptions import AlreadyEnqueued

from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeInvalidRequestError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.models.pdl import PDLElectricite
from app.worker.tasks.enedis_sync import (
    backfill_enedis_weekly,
    sync_enedis_monthly,
    sync_enedis_op,
    sync_enedis_pdl,
)


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _fake_settings():
    return SimpleNamespace(
        sync_enabled=True,
        sync_start_date=date(2020, 1, 1),
        sync_window_months=6,
        sync_chunk_months=12,
        sync_defer_spacing_seconds=2,
    )


def _fake_settings_disabled():
    settings = _fake_settings()
    settings.sync_enabled = False
    return settings


def _mock_task():
    """Mock a Procrastinate task's ``configure().defer_async()`` chain."""
    configured = AsyncMock()
    task = MagicMock()
    task.configure.return_value = configured
    return task, configured


class TestSyncEnedisOp:
    async def test_noop_when_consent_revoked(self):
        """GIVEN no active Enedis consent at execution time
        WHEN the OP-level sync runs
        THEN it skips without listing PDLs (revocation guard)."""
        session = AsyncMock()
        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=None),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.list_enedis_pdls",
                AsyncMock(),
            ) as list_pdls,
        ):
            result = await sync_enedis_op(
                op_id="123456789", date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"op_id": "123456789", "status": "skipped_no_consent"}
        list_pdls.assert_not_awaited()

    async def test_fans_out_one_job_per_pdl_with_stagger(self):
        """GIVEN an active consent and 2 electricity PDLs
        WHEN the OP-level sync runs
        THEN one per-PDL job is deferred per PDL, staggered and lock-protected."""
        session = AsyncMock()
        pdls = [SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4())]
        task, configured = _mock_task()

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.list_enedis_pdls",
                AsyncMock(return_value=pdls),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
        ):
            result = await sync_enedis_op(
                op_id="123456789", date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"op_id": "123456789", "status": "fanned_out", "deferred": 2}
        assert task.configure.call_count == 2
        task.configure.assert_any_call(
            schedule_in={"seconds": 0},
            queueing_lock=f"enedis-sync-pdl-{pdls[0].id}",
        )
        task.configure.assert_any_call(
            schedule_in={"seconds": 2},
            queueing_lock=f"enedis-sync-pdl-{pdls[1].id}",
        )
        configured.defer_async.assert_any_await(
            pdl_id=str(pdls[0].id),
            date_debut="2020-01-01",
            date_fin="2026-07-01",
            backfill=False,
        )

    async def test_backfill_mode_uses_dedicated_pdl_lock_and_flag(self):
        """GIVEN an OP-level sync running in backfill mode
        WHEN it fans out per-PDL jobs
        THEN they use the dedicated backfill lock namespace and carry the
        flag, so they never collide with queued monthly jobs."""
        session = AsyncMock()
        pdls = [SimpleNamespace(id=uuid.uuid4())]
        task, configured = _mock_task()

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.list_enedis_pdls",
                AsyncMock(return_value=pdls),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
        ):
            result = await sync_enedis_op(
                op_id="123456789",
                date_debut="2020-01-01",
                date_fin="2026-07-01",
                backfill=True,
            )

        assert result == {"op_id": "123456789", "status": "fanned_out", "deferred": 1}
        task.configure.assert_called_once_with(
            schedule_in={"seconds": 0},
            queueing_lock=f"enedis-backfill-pdl-{pdls[0].id}",
        )
        configured.defer_async.assert_awaited_once_with(
            pdl_id=str(pdls[0].id),
            date_debut="2020-01-01",
            date_fin="2026-07-01",
            backfill=True,
        )

    async def test_swallows_already_enqueued(self):
        session = AsyncMock()
        pdls = [SimpleNamespace(id=uuid.uuid4())]
        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.list_enedis_pdls",
                AsyncMock(return_value=pdls),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
        ):
            result = await sync_enedis_op(
                op_id="123456789", date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"op_id": "123456789", "status": "fanned_out", "deferred": 0}


def _eligible_pdl(**overrides) -> PDLElectricite:
    """Transient Enedis electricity PDL (never flushed)."""
    fields = dict(
        id=uuid.uuid4(),
        op_id="123456789",
        pdl_identifier="12345678901234",
        est_communicant=True,
        distributeur="enedis",
    )
    fields.update(overrides)
    return PDLElectricite(**fields)


class TestSyncEnedisPdl:
    async def test_skips_when_pdl_not_found(self):
        session = AsyncMock()
        session.get.return_value = None
        pdl_id = str(uuid.uuid4())

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                AsyncMock(),
            ) as sync_readings,
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"pdl_id": pdl_id, "status": "skipped_pdl_not_found"}
        sync_readings.assert_not_awaited()

    async def test_noop_when_consent_revoked(self):
        """A job still queued when the consent is revoked becomes a no-op:
        this is how collection stops from the revocation date."""
        session = AsyncMock()
        session.get.return_value = _eligible_pdl()
        pdl_id = str(uuid.uuid4())

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=None),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                AsyncMock(),
            ) as sync_readings,
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"pdl_id": pdl_id, "status": "skipped_no_consent"}
        sync_readings.assert_not_awaited()

    async def test_skips_when_pdl_not_eligible(self):
        """A job deferred before the verification wrote ``distributeur`` (the
        creation hook) or for a PDL not connected to Enedis never reaches SGE."""
        session = AsyncMock()
        session.get.return_value = _eligible_pdl(distributeur=None)
        pdl_id = str(uuid.uuid4())

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                AsyncMock(),
            ) as sync_readings,
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"pdl_id": pdl_id, "status": "skipped_not_eligible"}
        sync_readings.assert_not_awaited()

    async def test_skips_when_pdl_is_not_electricity(self):
        session = AsyncMock()
        session.get.return_value = SimpleNamespace(
            id=uuid.uuid4(), op_id="123456789", pdl_identifier="12345678901234"
        )
        pdl_id = str(uuid.uuid4())

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                AsyncMock(),
            ) as sync_readings,
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {"pdl_id": pdl_id, "status": "skipped_not_eligible"}
        sync_readings.assert_not_awaited()

    async def test_syncs_readings_when_consent_active(self):
        session = AsyncMock()
        pdl = _eligible_pdl()
        session.get.return_value = pdl
        pdl_id = str(pdl.id)
        sync_readings = AsyncMock(
            return_value={"status": "success", "created": 12, "updated": 0}
        )

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                sync_readings,
            ),
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2020-01-01", date_fin="2026-07-01"
            )

        assert result == {
            "pdl_id": pdl_id,
            "status": "success",
            "created": 12,
            "updated": 0,
        }
        sync_readings.assert_awaited_once_with(
            session, pdl, date(2020, 1, 1), date(2026, 7, 1), backfill=False
        )
        # Subclass columns are loaded eagerly (no lazy load under AsyncSession).
        _, kwargs = session.get.await_args
        assert kwargs["options"], "selectin_polymorphic option expected"

    async def test_forwards_backfill_flag(self):
        session = AsyncMock()
        pdl = _eligible_pdl()
        session.get.return_value = pdl
        sync_readings = AsyncMock(return_value={"status": "success"})

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_active_consentement_by_op_id",
                AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.sync_pdl_readings",
                sync_readings,
            ),
        ):
            await sync_enedis_pdl(
                pdl_id=str(pdl.id),
                date_debut="2020-01-01",
                date_fin="2026-07-01",
                backfill=True,
            )

        sync_readings.assert_awaited_once_with(
            session, pdl, date(2020, 1, 1), date(2026, 7, 1), backfill=True
        )


class TestSyncEnedisMonthly:
    async def test_defers_one_op_job_per_active_consent(self):
        """GIVEN two OPs with an active Enedis consent
        WHEN the monthly periodic sweep runs
        THEN one OP-level job is deferred per OP with the sliding window."""
        result_mock = MagicMock()
        result_mock.scalars.return_value = ["111111111", "222222222"]
        session = AsyncMock()
        session.execute.return_value = result_mock
        task, configured = _mock_task()

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.compute_sliding_window",
                return_value=(date(2026, 1, 1), date(2026, 7, 1)),
            ),
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
        ):
            result = await sync_enedis_monthly(timestamp=1750000000)

        assert result == {"status": "fanned_out", "deferred": 2, "total": 2}
        task.configure.assert_any_call(queueing_lock="enedis-sync-op-111111111")
        task.configure.assert_any_call(queueing_lock="enedis-sync-op-222222222")
        configured.defer_async.assert_any_await(
            op_id="111111111", date_debut="2026-01-01", date_fin="2026-07-01"
        )

    async def test_swallows_already_enqueued(self):
        result_mock = MagicMock()
        result_mock.scalars.return_value = ["111111111"]
        session = AsyncMock()
        session.execute.return_value = result_mock
        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
        ):
            result = await sync_enedis_monthly(timestamp=1750000000)

        assert result == {"status": "fanned_out", "deferred": 0, "total": 1}


class TestBackfillEnedisWeekly:
    async def test_runs_shared_sweep_and_wraps_result(self):
        """GIVEN the weekly periodic backfill task
        WHEN it runs
        THEN it delegates to the shared consented-OPs sweep and wraps the
        sweep counters in its result."""
        session = AsyncMock()
        sweep = AsyncMock(return_value={"total_ops": 1, "total_pdls": 2, "deferred": 2})

        with (
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service.backfill_all_consented_ops",
                sweep,
            ),
        ):
            result = await backfill_enedis_weekly(timestamp=1750000000)

        assert result == {
            "status": "fanned_out",
            "total_ops": 1,
            "total_pdls": 2,
            "deferred": 2,
        }
        sweep.assert_awaited_once_with(session)


class TestSyncEnedisPdlRetryPolicy:
    """Only transient SGE failures are retried; permanent ones fail at once."""

    @staticmethod
    def _decision(exception: Exception, attempts: int = 1):
        job = MagicMock(attempts=attempts)
        return sync_enedis_pdl.retry_strategy.get_retry_decision(
            exception=exception, job=job
        )

    def test_timeout_is_retried_with_exponential_backoff(self):
        """Procrastinate increments ``attempts`` when a job is fetched, so the
        first failure sees attempts=1: waits are base**2 then base**3."""
        now = datetime.now(UTC)
        first = self._decision(EnedisSgeTimeoutError(), attempts=1)
        second = self._decision(EnedisSgeTimeoutError(), attempts=2)
        assert first is not None and second is not None
        first_wait = (first.retry_at - now).total_seconds()
        second_wait = (second.retry_at - now).total_seconds()
        assert 8**2 - 2 <= first_wait <= 8**2 + 2
        assert 8**3 - 2 <= second_wait <= 8**3 + 2

    def test_api_error_is_retried(self):
        assert self._decision(EnedisSgeApiError("proxy unreachable")) is not None

    def test_invalid_request_is_not_retried(self):
        assert self._decision(EnedisSgeInvalidRequestError("bad request")) is None

    def test_point_not_found_is_not_retried(self):
        assert self._decision(EnedisSgePointNotFoundError("12345678901234")) is None

    def test_unexpected_error_is_not_retried(self):
        assert self._decision(RuntimeError("db down")) is None

    def test_exhausted_attempts_not_retried(self):
        assert self._decision(EnedisSgeTimeoutError(), attempts=3) is None


class TestSyncDisabledKillSwitch:
    """ENEDIS_SGE_SYNC_ENABLED=false neutralises jobs already in the queue."""

    @staticmethod
    def _disabled_settings():
        return patch(
            "app.worker.tasks.enedis_sync.get_enedis_sge_settings",
            return_value=_fake_settings_disabled(),
        )

    async def test_sync_enedis_op_skips(self):
        """GIVEN the kill switch is off
        WHEN the OP-level sync runs
        THEN it returns immediately without opening a session."""
        with (
            self._disabled_settings(),
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory"
            ) as session_factory,
        ):
            result = await sync_enedis_op(
                op_id="200000172",
                date_debut="2020-01-01",
                date_fin="2026-01-01",
            )

        assert result == {"op_id": "200000172", "status": "skipped_sync_disabled"}
        session_factory.assert_not_called()

    async def test_sync_enedis_pdl_skips(self):
        pdl_id = str(uuid.uuid4())
        with (
            self._disabled_settings(),
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory"
            ) as session_factory,
        ):
            result = await sync_enedis_pdl(
                pdl_id=pdl_id, date_debut="2026-01-01", date_fin="2026-07-01"
            )

        assert result == {"pdl_id": pdl_id, "status": "skipped_sync_disabled"}
        session_factory.assert_not_called()

    async def test_monthly_sweep_skips(self):
        with (
            self._disabled_settings(),
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory"
            ) as session_factory,
        ):
            result = await sync_enedis_monthly(timestamp=0)

        assert result == {
            "status": "skipped_sync_disabled",
            "deferred": 0,
            "total": 0,
        }
        session_factory.assert_not_called()

    async def test_weekly_backfill_skips(self):
        with (
            self._disabled_settings(),
            patch(
                "app.worker.tasks.enedis_sync.enedis_sync_service"
                ".backfill_all_consented_ops",
                AsyncMock(),
            ) as sweep,
            patch(
                "app.worker.tasks.enedis_sync._require_session_factory"
            ) as session_factory,
        ):
            result = await backfill_enedis_weekly(timestamp=0)

        assert result == {"status": "skipped_sync_disabled"}
        sweep.assert_not_awaited()
        session_factory.assert_not_called()
