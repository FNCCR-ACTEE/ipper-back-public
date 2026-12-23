"""Unit tests for the periodic adoption emails task (IS-2226)."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app.worker.tasks.adoption_email import send_adoption_emails_daily


_MODULE = "app.worker.tasks.adoption_email"
PARIS_TZ = ZoneInfo("Europe/Paris")

WEDNESDAY_9H = int(datetime(2026, 12, 16, 9, tzinfo=PARIS_TZ).timestamp())
FRIDAY_15H = int(datetime(2026, 12, 18, 15, tzinfo=PARIS_TZ).timestamp())
SATURDAY_9H = int(datetime(2026, 12, 19, 9, tzinfo=PARIS_TZ).timestamp())

RESULT = {
    "premiere_action": {"sent": 1, "failed": 0},
    "inventaire": {"sent": 0, "failed": 0},
    "inactivite": {"sent": 2, "failed": 0},
}


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def _run(timestamp: int):
    session = AsyncMock()
    sweep = AsyncMock(return_value=RESULT)
    with (
        patch(
            f"{_MODULE}.get_adoption_email_settings",
            return_value=SimpleNamespace(adoption_email_send_hour=9),
        ),
        patch(
            f"{_MODULE}.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(f"{_MODULE}.run_adoption_emails", sweep),
    ):
        result = await send_adoption_emails_daily(timestamp=timestamp)
    return result, sweep, session


class TestSendAdoptionEmailsDaily:
    async def test_runs_the_sweep_on_the_weekday_slot(self):
        """GIVEN the scheduler firing on a Wednesday at 9h (Europe/Paris)
        WHEN the task runs
        THEN the sweep is run at that instant and its result is returned
        """
        result, sweep, session = await _run(WEDNESDAY_9H)

        assert result == RESULT
        sweep.assert_awaited_once_with(
            session, now=datetime.fromtimestamp(WEDNESDAY_9H, tz=UTC)
        )

    async def test_skips_friday_afternoon_and_weekend(self):
        """GIVEN the scheduler firing on a Friday afternoon or a Saturday
        WHEN the task runs
        THEN nothing is sent
        """
        for timestamp in (FRIDAY_15H, SATURDAY_9H):
            result, sweep, _ = await _run(timestamp)

            assert result == {"skipped": "off_schedule"}
            sweep.assert_not_awaited()
