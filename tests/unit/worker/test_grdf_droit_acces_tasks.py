"""Unit tests of the GRDF ADICT access rights worker tasks."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfAuthError,
    GrdfDroitAccesConflictError,
    GrdfRateLimitError,
    GrdfTimeoutError,
)
from app.worker.tasks.grdf_droit_acces import (
    SKIPPED_SYNC_DISABLED,
    grdf_declarer_droit_pdl,
    grdf_declarer_droits_op,
    grdf_revoquer_droits_consentement,
    grdf_sync_droits_daily,
)


TASKS = "app.worker.tasks.grdf_droit_acces"
SERVICE = "app.services.grdf_droit_acces"
EXPIRATION = "app.services.consentement_expiration"
ECHEANCES = {"expiration": {"expires": 0, "emails": 0}, "rappel": {"rappels": 0}}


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


class TestKillSwitch:
    @pytest.mark.parametrize(
        ("task", "kwargs"),
        [
            (grdf_declarer_droits_op, {"op_id": "219400801"}),
            (grdf_declarer_droit_pdl, {"pdl_id": str(uuid.uuid4())}),
            (grdf_revoquer_droits_consentement, {"consentement_id": str(uuid.uuid4())}),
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

    async def test_disabled_sync_still_expires_the_consents(self):
        """GIVEN the GRDF kill switch
        WHEN the daily task runs
        THEN GRDF is not called but the consents reaching their end are
        still expired and reminded: a local rule."""
        session = AsyncMock()
        echeances = AsyncMock(return_value=ECHEANCES)
        sync = AsyncMock()
        with (
            patch(f"{TASKS}.get_grdf_adict_settings", return_value=_settings(False)),
            patch(
                f"{TASKS}.require_session_factory",
                return_value=_session_factory(session),
            ),
            patch(f"{EXPIRATION}.traiter_echeances", echeances),
            patch(f"{SERVICE}.sync_droits_acces", sync),
        ):
            result = await grdf_sync_droits_daily(timestamp=1_750_000_000)
        assert result == {**SKIPPED_SYNC_DISABLED, "echeances": ECHEANCES}
        echeances.assert_awaited_once_with(session)
        sync.assert_not_awaited()


class TestDelegation:
    async def test_declare_pdl_runs_the_service_with_a_client(self):
        session, client = AsyncMock(), AsyncMock()
        pdl_id = uuid.uuid4()
        declare = AsyncMock(return_value={"status": "declared", "etat": "A valider"})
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
            patch(f"{SERVICE}.declarer_droit_pdl", declare),
        ):
            result = await grdf_declarer_droit_pdl(pdl_id=str(pdl_id))

        declare.assert_awaited_once_with(session, client, pdl_id)
        assert result == {
            "pdl_id": str(pdl_id),
            "status": "declared",
            "etat": "A valider",
        }

    async def test_daily_sync_runs_the_service(self):
        session, client = AsyncMock(), AsyncMock()
        sync = AsyncMock(return_value={"status": "synced"})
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
            patch(f"{SERVICE}.sync_droits_acces", sync),
            patch(f"{EXPIRATION}.traiter_echeances", AsyncMock(return_value=ECHEANCES)),
        ):
            assert await grdf_sync_droits_daily(timestamp=1_750_000_000) == {
                "status": "synced",
                "echeances": ECHEANCES,
            }
        sync.assert_awaited_once_with(session, client)

    async def test_daily_sync_survives_a_failed_expiry_pass(self):
        """GIVEN an expiry pass that fails
        WHEN the daily task runs
        THEN the access rights are still synced and the failure is reported."""
        session, client = AsyncMock(), AsyncMock()
        sync = AsyncMock(return_value={"status": "synced"})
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
            patch(f"{SERVICE}.sync_droits_acces", sync),
            patch(
                f"{EXPIRATION}.traiter_echeances",
                AsyncMock(side_effect=RuntimeError("boom")),
            ),
        ):
            assert await grdf_sync_droits_daily(timestamp=1_750_000_000) == {
                "status": "synced",
                "echeances": {"status": "failed"},
            }
        sync.assert_awaited_once_with(session, client)


class TestRetryPolicy:
    """Only transient ADICT failures are retried; definitive ones fail at once."""

    @staticmethod
    def _decision(exception: Exception, attempts: int = 1):
        return grdf_declarer_droit_pdl.retry_strategy.get_retry_decision(
            exception=exception, job=MagicMock(attempts=attempts)
        )

    def test_timeout_is_retried_with_exponential_backoff(self):
        now = datetime.now(UTC)
        decision = self._decision(GrdfTimeoutError(), attempts=1)
        assert decision is not None
        wait = (decision.retry_at - now).total_seconds()
        assert 8**2 - 2 <= wait <= 8**2 + 2

    @pytest.mark.parametrize(
        "error",
        [GrdfApiError("503", upstream_status=503), GrdfRateLimitError("quota")],
    )
    def test_transient_errors_are_retried(self, error):
        assert self._decision(error) is not None

    @pytest.mark.parametrize(
        "error",
        [
            GrdfDroitAccesConflictError(code="1000000003", message="existe déjà"),
            GrdfAuthError("bad credentials", upstream_status=401),
            RuntimeError("db down"),
        ],
    )
    def test_definitive_errors_are_not_retried(self, error):
        assert self._decision(error) is None

    def test_exhausted_attempts_not_retried(self):
        assert self._decision(GrdfTimeoutError(), attempts=3) is None
