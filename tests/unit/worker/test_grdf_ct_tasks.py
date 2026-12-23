"""Unit tests of the GRDF technical and contractual data worker tasks."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.exceptions.grdf import GrdfPceNotFoundError, GrdfTimeoutError
from app.models.pdl import PDLElectricite, PDLGazNaturel
from app.services import grdf_droit_acces as droits_service
from app.worker.tasks.grdf_ct import (
    SKIPPED_SYNC_DISABLED,
    grdf_sync_ct_monthly,
    grdf_sync_ct_pdl,
)


TASKS = "app.worker.tasks.grdf_ct"
SERVICE = "app.services.pdl_grdf"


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
            (grdf_sync_ct_pdl, {"pdl_id": str(uuid.uuid4())}),
            (grdf_sync_ct_monthly, {"timestamp": 1_750_000_000}),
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


class TestSyncCtPdl:
    async def _run(self, pdl, sync, client=None):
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
            patch(f"{SERVICE}.sync_donnees_contractuelles_techniques", sync),
        ):
            return session, await grdf_sync_ct_pdl(pdl_id=str(uuid.uuid4()))

    async def test_runs_the_service_with_a_client(self):
        pdl, client = PDLGazNaturel(id=uuid.uuid4()), AsyncMock()
        sync = AsyncMock(return_value={"status": "synced", "updated": []})

        session, result = await self._run(pdl, sync, client)

        sync.assert_awaited_once_with(session, client, pdl)
        assert result["status"] == "synced"

    @pytest.mark.parametrize("pdl", [None, PDLElectricite(id=uuid.uuid4())])
    async def test_missing_or_non_gas_pdl_is_skipped(self, pdl):
        sync = AsyncMock()

        _, result = await self._run(pdl, sync)

        assert result["status"] == "skipped_not_gaz_naturel"
        sync.assert_not_awaited()


class TestSyncCtMonthly:
    async def test_runs_the_fan_out(self):
        session = AsyncMock()
        fan_out = AsyncMock(
            return_value={"status": "fanned_out", "total": 2, "deferred": 2}
        )
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(True)),
            patch(
                f"{TASKS}.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(f"{SERVICE}.sync_ct_all", fan_out),
        ):
            result = await grdf_sync_ct_monthly(timestamp=1_750_000_000)

        fan_out.assert_awaited_once_with(session)
        assert result == {"status": "fanned_out", "total": 2, "deferred": 2}

    async def test_only_active_rights_are_listed(self):
        """The fan-out query keeps the ``active`` rights of an active consent."""
        session = AsyncMock()
        session.execute.return_value.scalars = MagicMock(return_value=[])

        await droits_service.list_active_droit_pdl_ids(session)

        statement = str(
            session.execute.await_args.args[0].compile(
                compile_kwargs={"literal_binds": True}
            )
        )
        assert "grdf_droit_acces.etat = 'active'" in statement
        assert "consentement_collecte.status = 'active'" in statement
        assert "a_valider" not in statement


class TestDeferSyncCtPdl:
    async def test_defers_with_a_per_pdl_queueing_lock(self):
        configured = MagicMock()
        configured.defer_async = AsyncMock()
        task = MagicMock()
        task.configure.return_value = configured
        pdl_id = uuid.uuid4()
        with patch(f"{TASKS}.grdf_sync_ct_pdl", task):
            assert await droits_service.defer_sync_ct_pdl(pdl_id) is True

        assert (
            task.configure.call_args.kwargs["queueing_lock"]
            == f"grdf-sync-ct-pdl-{pdl_id}"
        )
        configured.defer_async.assert_awaited_once_with(pdl_id=str(pdl_id))


class TestRetryPolicy:
    @staticmethod
    def _decision(exception: Exception):
        return grdf_sync_ct_pdl.retry_strategy.get_retry_decision(
            exception=exception, job=MagicMock(attempts=1)
        )

    def test_timeout_is_retried(self):
        assert self._decision(GrdfTimeoutError()) is not None

    def test_unknown_pce_is_not_retried(self):
        assert self._decision(GrdfPceNotFoundError("09999999900617")) is None
