"""Unit tests for queue_transactional_email(), the worker-side email queueing helper."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

from procrastinate.exceptions import AlreadyEnqueued
import pytest

from app.enums.email_queue_result import EmailQueueResultEnum
from app.services.transactional_email import queue_transactional_email


def _mock_task():
    """Mock a Procrastinate task's ``configure().defer_async()`` chain."""
    configured = AsyncMock()
    task = MagicMock()
    task.configure.return_value = configured
    return task, configured


@pytest.mark.asyncio
async def test_queues_the_template_without_lock():
    """
    GIVEN a reachable worker connector
    WHEN queueing an email without lock
    THEN send_email is deferred with the recipient, template and params, no lock
    """
    task, configured = _mock_task()

    with patch("app.services.transactional_email.send_email", task):
        result = await queue_transactional_email(
            to_email="alice@example.com", template_id=7, params={"prenom": "Alice"}
        )

    assert result is EmailQueueResultEnum.queued
    task.configure.assert_called_once_with(queueing_lock=None)
    configured.defer_async.assert_awaited_once_with(
        to_email="alice@example.com", template_id=7, params={"prenom": "Alice"}
    )


@pytest.mark.asyncio
async def test_queues_the_template_with_lock():
    """
    GIVEN a queueing lock
    WHEN queueing an email
    THEN the lock is passed to configure() so a duplicate defer is dropped
    """
    task, _configured = _mock_task()

    with patch("app.services.transactional_email.send_email", task):
        result = await queue_transactional_email(
            to_email="alice@example.com",
            template_id=7,
            params={},
            queueing_lock="welcome-email-42",
        )

    assert result is EmailQueueResultEnum.queued
    task.configure.assert_called_once_with(queueing_lock="welcome-email-42")


@pytest.mark.asyncio
async def test_duplicate_defer_is_dropped_without_raising(caplog):
    """
    GIVEN a job already queued under the same lock
    WHEN queueing the email again
    THEN AlreadyEnqueued is swallowed, logged at INFO and reported as already_queued

    ``already_queued`` stays distinct from ``failed``: the email is on its way.
    """
    task, configured = _mock_task()
    configured.defer_async.side_effect = AlreadyEnqueued("already queued")

    with (
        patch("app.services.transactional_email.send_email", task),
        caplog.at_level(logging.INFO, logger="app.services.transactional_email"),
    ):
        result = await queue_transactional_email(
            to_email="alice@example.com",
            template_id=7,
            params={},
            queueing_lock="welcome-email-42",
        )

    assert result is EmailQueueResultEnum.already_queued
    assert result.is_queued is True
    assert "already queued" in caplog.text


@pytest.mark.asyncio
async def test_connector_failure_is_logged_not_raised(caplog):
    """
    GIVEN an unavailable worker connector
    WHEN queueing an email
    THEN the exception is logged and reported as failed, the caller never fails
    """
    task, configured = _mock_task()
    configured.defer_async.side_effect = ConnectionError("db down")

    with (
        patch("app.services.transactional_email.send_email", task),
        caplog.at_level(logging.ERROR, logger="app.services.transactional_email"),
    ):
        result = await queue_transactional_email(
            to_email="alice@example.com", template_id=7, params={}
        )

    assert result is EmailQueueResultEnum.failed
    assert result.is_queued is False
    assert "Failed to queue email" in caplog.text
