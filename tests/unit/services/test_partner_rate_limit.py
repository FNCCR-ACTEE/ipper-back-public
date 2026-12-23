"""Unit tests of the partner API rate limit helpers (pure functions)."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.services.partner_rate_limit import (
    effective_limit,
    retry_after_seconds,
    window_start,
)


class TestEffectiveLimit:
    def test_key_value_wins_over_default(self):
        """
        GIVEN a key with its own rate_limit_per_min
        WHEN the effective limit is computed
        THEN the key's value is used, not the default
        """
        settings = SimpleNamespace(default_rate_limit_per_min=60)

        assert effective_limit(120, settings) == 120

    def test_default_applies_without_key_value(self):
        """
        GIVEN a key without rate_limit_per_min
        WHEN the effective limit is computed
        THEN the configured default applies
        """
        settings = SimpleNamespace(default_rate_limit_per_min=60)

        assert effective_limit(None, settings) == 60

    def test_zero_default_disables_the_limit(self):
        """
        GIVEN a default of 0 and a key without its own value
        WHEN the effective limit is computed
        THEN 0 is returned, which the dependency treats as "no limit"
        """
        settings = SimpleNamespace(default_rate_limit_per_min=0)

        assert effective_limit(None, settings) == 0


class TestWindow:
    def test_window_start_truncates_to_the_minute(self):
        """
        GIVEN an instant inside a minute
        WHEN its window start is computed
        THEN seconds and microseconds are dropped
        """
        now = datetime(2026, 11, 25, 10, 42, 37, 123456, tzinfo=UTC)

        assert window_start(now) == datetime(2026, 11, 25, 10, 42, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("second", "expected"),
        [(0, 60), (1, 59), (30, 30), (59, 1)],
    )
    def test_retry_after_counts_down_to_the_next_minute(self, second, expected):
        """
        GIVEN an instant at a given second of the minute
        WHEN Retry-After is computed
        THEN it is the number of seconds left until the next minute, at least 1
        """
        now = datetime(2026, 11, 25, 10, 42, second, tzinfo=UTC)

        assert retry_after_seconds(now) == expected
