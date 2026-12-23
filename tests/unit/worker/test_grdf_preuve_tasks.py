"""Unit tests of the GRDF ADICT consent proofs worker task (IS-2054).

The rules of the check (a proof sent once, alerts) are tested with the
service, in ``tests/unit/services/test_grdf_preuve.py``.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.exceptions.grdf import GrdfAuthError, GrdfTimeoutError
from app.worker.tasks.grdf_preuve import SKIPPED_SYNC_DISABLED, grdf_preuves_check


TASKS = "app.worker.tasks.grdf_preuve"
SERVICE = "app.services.grdf_preuve"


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


class TestGrdfPreuvesCheck:
    async def test_disabled_sync_is_a_noop(self):
        factory = MagicMock()
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(False)),
            patch(f"{TASKS}.require_session_factory", factory),
        ):
            assert await grdf_preuves_check() == SKIPPED_SYNC_DISABLED
        factory.assert_not_called()

    async def test_runs_the_service_with_a_client(self):
        session, client = AsyncMock(), AsyncMock()
        verifier = AsyncMock(return_value={"status": "checked", "transmises": 1})
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(True)),
            patch(
                f"{TASKS}.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(
                "app.integrations.grdf.factory.get_grdf_adict_client",
                return_value=_client_cm(client),
            ),
            patch(f"{SERVICE}.verifier_preuves", verifier),
        ):
            assert await grdf_preuves_check() == {
                "status": "checked",
                "transmises": 1,
            }
        verifier.assert_awaited_once_with(session, client)

    def test_only_transient_failures_are_retried(self):
        strategy = grdf_preuves_check.retry_strategy
        job = MagicMock(attempts=1)
        assert strategy.get_retry_decision(exception=GrdfTimeoutError(), job=job)
        assert (
            strategy.get_retry_decision(
                exception=GrdfAuthError.__new__(GrdfAuthError), job=job
            )
            is None
        )
