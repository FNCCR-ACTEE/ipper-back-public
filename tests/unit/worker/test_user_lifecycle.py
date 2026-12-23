"""Unit tests for the J+1 welcome-reminder Procrastinate task."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from procrastinate.exceptions import AlreadyEnqueued

from app.constants.email import BREVO_TEMPLATE_RAPPEL_CONNEXION_J1
from app.worker.tasks.user_lifecycle import send_welcome_reminder


def _session_factory_returning(user):
    """Build a session-factory mock whose query resolves to ``user``."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = user

    session = AsyncMock()
    session.execute.return_value = result

    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


class TestSendWelcomeReminder:
    async def test_noop_when_user_ineligible_or_not_found(self):
        """GIVEN the eligibility query returns no user (not found / inactive / no OP role)
        WHEN send_welcome_reminder runs
        THEN it returns 'ineligible' and defers no email."""
        user_id = str(uuid.uuid4())
        factory = _session_factory_returning(None)

        with (
            patch(
                "app.worker.tasks.user_lifecycle.require_session_factory",
                return_value=factory,
            ),
            patch("app.worker.tasks.user_lifecycle.send_email") as mock_send_email,
        ):
            result = await send_welcome_reminder(user_id=user_id)

        assert result == {"user_id": user_id, "status": "ineligible"}
        mock_send_email.configure.assert_not_called()

    async def test_defers_email_when_user_eligible(self):
        """GIVEN an eligible user (active + OP role)
        WHEN send_welcome_reminder runs
        THEN it defers the J+1 template with the user's prenom and returns 'email_queued'."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Alice", email="alice@example.com")
        factory = _session_factory_returning(user)

        configured = AsyncMock()
        mock_send_email = MagicMock()
        mock_send_email.configure.return_value = configured

        with (
            patch(
                "app.worker.tasks.user_lifecycle.require_session_factory",
                return_value=factory,
            ),
            patch("app.worker.tasks.user_lifecycle.send_email", mock_send_email),
        ):
            result = await send_welcome_reminder(user_id=user_id)

        assert result == {"user_id": user_id, "status": "email_queued"}
        mock_send_email.configure.assert_called_once_with(
            queueing_lock=f"welcome-reminder-{user_id}"
        )
        configured.defer_async.assert_awaited_once_with(
            to_email="alice@example.com",
            template_id=BREVO_TEMPLATE_RAPPEL_CONNEXION_J1,
            params={"prenom": "Alice"},
        )

    async def test_handles_already_enqueued(self):
        """GIVEN the email is already queued for this user
        WHEN send_welcome_reminder runs
        THEN it returns 'email_already_queued' without raising."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Alice", email="alice@example.com")
        factory = _session_factory_returning(user)

        configured = AsyncMock()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")
        mock_send_email = MagicMock()
        mock_send_email.configure.return_value = configured

        with (
            patch(
                "app.worker.tasks.user_lifecycle.require_session_factory",
                return_value=factory,
            ),
            patch("app.worker.tasks.user_lifecycle.send_email", mock_send_email),
        ):
            result = await send_welcome_reminder(user_id=user_id)

        assert result == {"user_id": user_id, "status": "email_already_queued"}
