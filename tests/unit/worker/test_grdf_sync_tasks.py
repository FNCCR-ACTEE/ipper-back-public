"""Unit tests of the GRDF consumption collection worker tasks."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfDroitAccesRequiredError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
    GrdfTimeoutError,
)
from app.models.pdl import PDLElectricite, PDLGazNaturel
from app.services import grdf_sync as service
from app.services.consommation_pdl_enedis import fetch_consommations_lock
from app.worker.tasks.consommation_pdl_grdf import fetch_consommations_grdf
from app.worker.tasks.grdf_sync import (
    SKIPPED_SYNC_DISABLED,
    grdf_backfill_pdl,
    grdf_sync_informatives_daily,
    grdf_sync_op,
    grdf_sync_pdl,
    grdf_sync_publiees_monthly,
)


TASKS = "app.worker.tasks.grdf_sync"
SERVICE = "app.services.grdf_sync"
DROITS = "app.services.grdf_droit_acces"
OP_ID = "219400801"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


@asynccontextmanager
async def _client_cm(client):
    yield client


def _settings(enabled: bool):
    return SimpleNamespace(sync_enabled=enabled)


def _session_returning(pdl) -> AsyncMock:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = pdl
    session.execute.return_value = result
    return session


class TestKillSwitch:
    @pytest.mark.parametrize(
        ("task", "kwargs"),
        [
            (grdf_backfill_pdl, {"pdl_id": str(uuid.uuid4())}),
            (grdf_sync_pdl, {"pdl_id": str(uuid.uuid4())}),
            (grdf_sync_publiees_monthly, {"timestamp": 1_750_000_000}),
            (grdf_sync_informatives_daily, {"timestamp": 1_750_000_000}),
        ],
    )
    async def test_disabled_sync_is_a_noop(self, task, kwargs):
        factory = MagicMock()
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(False)),
            patch(f"{TASKS}.require_session_factory", factory),
        ):
            assert await task(**kwargs) == SKIPPED_SYNC_DISABLED
        factory.assert_not_called()

    async def test_disabled_sync_skips_the_op_fan_out(self):
        factory = MagicMock()
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(False)),
            patch(f"{TASKS}.require_session_factory", factory),
        ):
            result = await grdf_sync_op(op_id=OP_ID)

        assert result == {"op_id": OP_ID, "status": "skipped_sync_disabled"}
        factory.assert_not_called()

    async def test_disabled_sync_skips_the_on_demand_fetch(self):
        factory = MagicMock()
        with (
            patch(
                "app.worker.tasks.consommation_pdl_grdf.get_grdf_adict_settings",
                return_value=_settings(False),
            ),
            patch(
                "app.worker.tasks.consommation_pdl_grdf.require_session_factory",
                factory,
            ),
        ):
            result = await fetch_consommations_grdf(pdl_id=str(uuid.uuid4()))

        assert result["status"] == "skipped_sync_disabled"
        factory.assert_not_called()


class TestSyncPdl:
    async def _run(self, task, pdl, sync, client=None, **kwargs):
        session = _session_returning(pdl)
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(True)),
            patch(
                f"{TASKS}.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.integrations.grdf.factory.get_grdf_adict_client",
                return_value=_client_cm(client or AsyncMock()),
            ),
            patch(f"{SERVICE}.sync_pdl_readings", sync),
        ):
            return session, await task(pdl_id=str(uuid.uuid4()), **kwargs)

    async def test_backfill_runs_the_full_history(self):
        pdl, client = PDLGazNaturel(id=uuid.uuid4()), AsyncMock()
        sync = AsyncMock(return_value={"status": "success", "created": 3})

        session, result = await self._run(grdf_backfill_pdl, pdl, sync, client)

        sync.assert_awaited_once_with(session, client, pdl, None, None, backfill=True)
        assert result["status"] == "success"

    async def test_sync_forwards_the_window(self):
        from datetime import date

        pdl, client = PDLGazNaturel(id=uuid.uuid4()), AsyncMock()
        sync = AsyncMock(return_value={"status": "success"})

        session, _ = await self._run(
            grdf_sync_pdl,
            pdl,
            sync,
            client,
            date_debut="2026-05-01",
            date_fin="2026-11-01",
        )

        sync.assert_awaited_once_with(
            session, client, pdl, date(2026, 5, 1), date(2026, 11, 1), backfill=False
        )

    @pytest.mark.parametrize("pdl", [None, PDLElectricite(id=uuid.uuid4())])
    async def test_missing_or_non_gas_pdl_is_skipped(self, pdl):
        sync = AsyncMock()

        _, result = await self._run(grdf_sync_pdl, pdl, sync)

        assert result["status"] == "skipped_not_gaz_naturel"
        sync.assert_not_awaited()


class TestSyncOp:
    async def _run(self, consent, **kwargs):
        session = AsyncMock()
        backfill = AsyncMock(
            return_value={"total_ops": 1, "total_pdls": 2, "deferred": 2}
        )
        monthly = AsyncMock(
            return_value={"status": "fanned_out", "total": 2, "deferred": 2}
        )
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(True)),
            patch(
                f"{TASKS}.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                f"{DROITS}.get_active_grdf_consentement",
                AsyncMock(return_value=consent),
            ),
            patch(f"{SERVICE}.backfill_pdls", backfill),
            patch(f"{SERVICE}.sync_op", monthly),
        ):
            result = await grdf_sync_op(op_id=OP_ID, **kwargs)
        return session, result, backfill, monthly

    async def test_revoked_consent_is_a_noop(self):
        _, result, backfill, monthly = await self._run(None, backfill=True)

        assert result == {"op_id": OP_ID, "status": "skipped_no_consent"}
        backfill.assert_not_awaited()
        monthly.assert_not_awaited()

    async def test_backfill_fans_out_the_pending_pdls_of_the_op(self):
        session, result, backfill, monthly = await self._run(MagicMock(), backfill=True)

        backfill.assert_awaited_once_with(session, OP_ID)
        monthly.assert_not_awaited()
        assert result["status"] == "fanned_out"
        assert result["deferred"] == 2

    async def test_sync_fans_out_every_frequency_of_the_op(self):
        session, result, backfill, sync_op = await self._run(MagicMock())

        sync_op.assert_awaited_once_with(session, OP_ID)
        backfill.assert_not_awaited()
        assert result["status"] == "fanned_out"


class TestDeferHelpers:
    @staticmethod
    def _task():
        configured = MagicMock()
        configured.defer_async = AsyncMock()
        task = MagicMock()
        task.configure.return_value = configured
        return task, configured

    async def test_backfill_uses_a_per_pdl_queueing_lock(self):
        task, configured = self._task()
        pdl_id = uuid.uuid4()
        with patch(f"{TASKS}.grdf_backfill_pdl", task):
            assert (
                await service.defer_pdl_backfill(pdl_id, schedule_in_seconds=4) is True
            )

        assert task.configure.call_args.kwargs == {
            "schedule_in": {"seconds": 4},
            "queueing_lock": f"grdf-backfill-pdl-{pdl_id}",
            "lock": fetch_consommations_lock(pdl_id),
        }
        configured.defer_async.assert_awaited_once_with(pdl_id=str(pdl_id))

    async def test_sync_shares_the_execution_lock_of_the_pdl(self):
        """One queueing lock per job type, one execution lock per PDL: the
        backfill, the regular sync and the on-demand fetch of a PDL never
        run at the same time (their upserts are SELECT then INSERT)."""
        from datetime import date

        task, configured = self._task()
        pdl_id = uuid.uuid4()
        with patch(f"{TASKS}.grdf_sync_pdl", task):
            await service.defer_pdl_sync(pdl_id, date(2026, 5, 1), date(2026, 11, 1))

        assert task.configure.call_args.kwargs == {
            "schedule_in": {"seconds": 0},
            "queueing_lock": f"grdf-sync-pdl-{pdl_id}",
            "lock": fetch_consommations_lock(pdl_id),
        }
        configured.defer_async.assert_awaited_once_with(
            pdl_id=str(pdl_id), date_debut="2026-05-01", date_fin="2026-11-01"
        )

    async def test_nothing_is_deferred_when_sync_is_disabled(self):
        task, configured = self._task()
        with (
            patch(f"{TASKS}.grdf_backfill_pdl", task),
            patch(f"{DROITS}.get_grdf_adict_settings", return_value=_settings(False)),
        ):
            assert await service.defer_pdl_backfill(uuid.uuid4()) is False

        configured.defer_async.assert_not_awaited()


class TestRetryPolicy:
    @staticmethod
    def _decision(task, exception: Exception):
        return task.retry_strategy.get_retry_decision(
            exception=exception, job=MagicMock(attempts=1)
        )

    @pytest.mark.parametrize(
        "task", [grdf_backfill_pdl, grdf_sync_pdl, fetch_consommations_grdf]
    )
    @pytest.mark.parametrize(
        "exception",
        [
            GrdfTimeoutError(),
            GrdfApiError("HTTP 503", upstream_status=503),
            GrdfRateLimitError(),
            GrdfRestitutionRetryError(pce="09999999900617"),
        ],
    )
    def test_transient_errors_are_retried(self, task, exception):
        assert self._decision(task, exception) is not None

    @pytest.mark.parametrize(
        "task", [grdf_backfill_pdl, grdf_sync_pdl, fetch_consommations_grdf]
    )
    def test_access_right_refusal_is_not_retried(self, task):
        error = GrdfDroitAccesRequiredError(pce="09999999900617", code="1000001")

        assert self._decision(task, error) is None
