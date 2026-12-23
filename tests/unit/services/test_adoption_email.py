"""Unit tests for the send slot and the sweep entry point of the adoption
emails (IS-2226)."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.services.adoption_email import is_send_slot, run_adoption_emails


_MODULE = "app.services.adoption_email"
PARIS_TZ = ZoneInfo("Europe/Paris")
SEND_HOUR = 9

RESULT = {
    "premiere_action": {"sent": 1, "failed": 0},
    "inventaire": {"sent": 0, "failed": 0},
    "inactivite": {"sent": 2, "failed": 0},
}


def _paris(year: int, month: int, day: int, hour: int) -> datetime:
    return datetime(year, month, day, hour, tzinfo=PARIS_TZ)


class TestIsSendSlot:
    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            (_paris(2026, 12, 14, 9), True),  # Monday morning: catch-up of the weekend
            (_paris(2026, 12, 16, 9), True),  # Wednesday
            (_paris(2026, 12, 18, 9), True),  # Friday morning
            (_paris(2026, 12, 18, 15), False),  # Friday afternoon
            (_paris(2026, 12, 19, 9), False),  # Saturday
            (_paris(2026, 12, 20, 9), False),  # Sunday
            (_paris(2026, 12, 16, 8), False),  # before the slot
            (_paris(2026, 12, 16, 10), False),  # after the slot
            (_paris(2026, 7, 15, 9), True),  # summer time
        ],
    )
    def test_weekday_morning_only(self, now, expected):
        """GIVEN an instant in Europe/Paris
        WHEN the slot is evaluated
        THEN it is open from Monday to Friday at the configured hour only,
             in winter as in summer time
        """
        assert is_send_slot(now, SEND_HOUR) is expected

    def test_instant_is_converted_to_paris_time(self):
        """GIVEN 08:00 UTC in winter (09:00 in Paris) and in summer (10:00)
        WHEN the slot is evaluated
        THEN only the winter instant matches the 9h slot
        """
        utc = ZoneInfo("UTC")

        assert is_send_slot(datetime(2026, 1, 14, 8, tzinfo=utc), SEND_HOUR) is True
        assert is_send_slot(datetime(2026, 7, 15, 8, tzinfo=utc), SEND_HOUR) is False


async def _run_sweep(*, brevo_key: str = "test-key", now: datetime | None = None):
    session = AsyncMock()
    service = MagicMock()
    settings = SimpleNamespace(adoption_email_send_hour=SEND_HOUR)
    sweep = AsyncMock(return_value=RESULT)
    with (
        patch(f"{_MODULE}.get_adoption_email_settings", return_value=settings),
        patch(
            f"{_MODULE}.get_email_settings",
            return_value=SimpleNamespace(brevo_api_key=brevo_key),
        ),
        patch(
            f"{_MODULE}.get_settings",
            return_value=SimpleNamespace(front_url="https://ipper.test"),
        ),
        patch(f"{_MODULE}.get_brevo_email_service", return_value=service),
        patch(f"{_MODULE}.send_adoption_emails", sweep),
    ):
        result = await run_adoption_emails(session, now=now)
    return result, sweep, session, service, settings


class TestRunAdoptionEmails:
    async def test_runs_the_sweep_at_the_given_instant(self):
        """GIVEN a configured Brevo key and an instant
        WHEN the sweep entry point runs
        THEN the sweep is called with the instant, the settings and the login
             link, and its result is returned
        """
        now = datetime(2026, 12, 16, 8, tzinfo=UTC)

        result, sweep, session, service, settings = await _run_sweep(now=now)

        assert result == RESULT
        sweep.assert_awaited_once_with(
            session,
            service,
            now=now,
            settings=settings,
            login_url="https://ipper.test/login",
        )

    async def test_defaults_to_the_current_instant_whatever_the_slot(self):
        """GIVEN no instant (admin on-demand run)
        WHEN the sweep entry point runs
        THEN the sweep is run at the current instant, with no slot check
        """
        before = datetime.now(UTC)

        result, sweep, *_ = await _run_sweep()

        assert result == RESULT
        assert before <= sweep.await_args.kwargs["now"] <= datetime.now(UTC)

    async def test_skips_when_brevo_is_disabled(self):
        """GIVEN an empty BREVO_API_KEY
        WHEN the sweep entry point runs
        THEN nothing is sent nor recorded
        """
        result, sweep, *_ = await _run_sweep(brevo_key="")

        assert result == {"skipped": "brevo_disabled"}
        sweep.assert_not_awaited()
