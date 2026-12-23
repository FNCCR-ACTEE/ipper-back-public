"""Unit tests for the Procrastinate email-sending task."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.exceptions.email import EmailSendError
from app.worker.tasks.email_task import send_email


class TestSendEmailTask:
    async def test_returns_sent_dict_when_brevo_succeeds(self):
        """GIVEN Brevo is enabled and the send succeeds
        WHEN send_email runs
        THEN it returns a sent dict and forwards the template + params."""
        mock_service = AsyncMock()
        mock_service.send_template.return_value = True

        with (
            patch(
                "app.worker.tasks.email_task.get_email_settings",
                return_value=SimpleNamespace(brevo_api_key="key"),
            ),
            patch(
                "app.worker.tasks.email_task.get_brevo_email_service",
                return_value=mock_service,
            ),
        ):
            result = await send_email(
                to_email="alice@example.com",
                template_id=35,
                params={"prenom": "Alice"},
            )

        assert result == {
            "to_email": "alice@example.com",
            "template_id": 35,
            "sent": True,
        }
        mock_service.send_template.assert_awaited_once_with(
            to_email="alice@example.com",
            template_id=35,
            params={"prenom": "Alice"},
        )

    async def test_raises_when_brevo_reports_failure(self):
        """GIVEN Brevo is enabled but the send fails
        WHEN send_email runs
        THEN it raises EmailSendError so Procrastinate retries."""
        mock_service = AsyncMock()
        mock_service.send_template.return_value = False

        with (
            patch(
                "app.worker.tasks.email_task.get_email_settings",
                return_value=SimpleNamespace(brevo_api_key="key"),
            ),
            patch(
                "app.worker.tasks.email_task.get_brevo_email_service",
                return_value=mock_service,
            ),
        ):
            with pytest.raises(EmailSendError):
                await send_email(
                    to_email="alice@example.com",
                    template_id=35,
                    params={"prenom": "Alice"},
                )

    async def test_noops_when_brevo_disabled(self):
        """GIVEN Brevo is disabled (empty BREVO_API_KEY)
        WHEN send_email runs
        THEN it returns a skipped dict without raising or calling Brevo."""
        mock_service = AsyncMock()

        with (
            patch(
                "app.worker.tasks.email_task.get_email_settings",
                return_value=SimpleNamespace(brevo_api_key=""),
            ),
            patch(
                "app.worker.tasks.email_task.get_brevo_email_service",
                return_value=mock_service,
            ),
        ):
            result = await send_email(
                to_email="alice@example.com",
                template_id=35,
                params={"prenom": "Alice"},
            )

        assert result == {
            "to_email": "alice@example.com",
            "template_id": 35,
            "skipped": "brevo_disabled",
        }
        mock_service.send_template.assert_not_called()
