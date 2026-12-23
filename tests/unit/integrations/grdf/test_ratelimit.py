"""Unit tests of the process-wide ADICT rate limiter (fake clock, no real sleep)."""

import asyncio

import pytest

from app.constants.grdf import GRDF_ADICT_RATE_PER_SECOND
from app.integrations.grdf.ratelimit import (
    AsyncRateLimiter,
    get_rate_limiter,
    reset_rate_limiter_for_tests,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _limiter(rate: float = 1.0) -> tuple[AsyncRateLimiter, FakeClock]:
    clock = FakeClock()
    return AsyncRateLimiter(rate, clock=clock, sleep=clock.sleep), clock


async def test_first_call_never_waits():
    limiter, clock = _limiter()

    await limiter.acquire()

    assert clock.sleeps == []


async def test_second_call_waits_for_the_remaining_interval():
    limiter, clock = _limiter(rate=1.0)
    await limiter.acquire()
    clock.now += 0.25

    await limiter.acquire()

    assert clock.sleeps == [pytest.approx(0.75)]


async def test_no_wait_once_the_interval_has_elapsed():
    limiter, clock = _limiter(rate=2.0)
    await limiter.acquire()
    clock.now += 0.6

    await limiter.acquire()

    assert clock.sleeps == []


async def test_concurrent_callers_are_serialised():
    limiter, clock = _limiter(rate=1.0)

    await asyncio.gather(*(limiter.acquire() for _ in range(3)))

    assert clock.sleeps == [pytest.approx(1.0), pytest.approx(1.0)]


async def test_five_calls_take_at_least_four_seconds():
    """Contractual quota of one request per second: five calls in a row
    cannot complete in less than four seconds."""
    limiter, clock = _limiter(rate=GRDF_ADICT_RATE_PER_SECOND)
    start = clock.now

    for _ in range(5):
        await limiter.acquire()

    assert clock.now - start >= 4.0
    assert len(clock.sleeps) == 4


def test_rate_must_be_positive():
    with pytest.raises(ValueError):
        AsyncRateLimiter(0)


def test_survives_a_new_event_loop():
    limiter, clock = _limiter(rate=1.0)

    asyncio.run(limiter.acquire())
    clock.now += 0.5
    asyncio.run(limiter.acquire())

    assert clock.sleeps == [pytest.approx(0.5)]


def test_process_limiter_is_shared_and_rebuilt_when_the_rate_changes():
    reset_rate_limiter_for_tests()

    first = get_rate_limiter()

    assert first.rate_per_second == GRDF_ADICT_RATE_PER_SECOND == 1.0
    assert get_rate_limiter(1.0) is first
    assert get_rate_limiter(2.0) is not first
    assert get_rate_limiter(2.0).rate_per_second == 2.0
