"""Unit tests for send_welcome_email()."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.constants.email import BREVO_TEMPLATE_BIENVENUE
from app.services.user import send_welcome_email


def _make_user(email: str, prenom: str | None = "Alice"):
    user = MagicMock()
    user.id = uuid4()
    user.email = email
    user.prenom = prenom
    return user


@pytest.mark.asyncio
async def test_send_welcome_email_queues_template_with_user_lock():
    """
    GIVEN a new user
    WHEN send_welcome_email is called
    THEN template 7 is queued for the user with a per-user lock
    """
    user = _make_user("alice@example.com", prenom="Alice")
    queue = AsyncMock(return_value=True)

    with patch("app.services.user.queue_transactional_email", queue):
        queued = await send_welcome_email(user)

    assert queued is True
    queue.assert_awaited_once_with(
        to_email="alice@example.com",
        template_id=BREVO_TEMPLATE_BIENVENUE,
        params={"prenom": "Alice"},
        queueing_lock=f"welcome-email-{user.id}",
    )


@pytest.mark.asyncio
async def test_send_welcome_email_reports_queue_failure_without_raising():
    """
    GIVEN the queue helper refuses the job
    WHEN send_welcome_email is called
    THEN False is returned and nothing propagates to the login flow
    """
    user = _make_user("alice@example.com")

    with patch(
        "app.services.user.queue_transactional_email",
        AsyncMock(return_value=False),
    ):
        assert await send_welcome_email(user) is False


@pytest.mark.asyncio
async def test_send_welcome_email_no_prenom():
    """
    GIVEN a user with prenom=None
    WHEN send_welcome_email is called
    THEN params.prenom is an empty string
    """
    user = _make_user("nofirstname@example.com", prenom=None)
    queue = AsyncMock(return_value=True)

    with patch("app.services.user.queue_transactional_email", queue):
        await send_welcome_email(user)

    assert queue.await_args.kwargs["params"] == {"prenom": ""}
