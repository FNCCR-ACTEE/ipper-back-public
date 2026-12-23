"""Pacing of the ADICT calls at the contractual rate
(:data:`GRDF_ADICT_RATE_PER_SECOND`, every endpoint included, for the whole
third party).

One :class:`AsyncRateLimiter` is shared by the process (API and worker each
run their own), so the worker jobs and the on-demand calls of one process
never burst. The lock is recreated per event loop: an ``asyncio.Lock`` binds
to the loop of its first waiter and then refuses any other loop, which bites
under pytest (one loop per test) and after ``asyncio.run`` restarts.
"""

import asyncio
from collections.abc import Awaitable, Callable
import time

from app.constants.grdf import GRDF_ADICT_RATE_PER_SECOND


class AsyncRateLimiter:
    """Spaces the ``acquire()`` calls of one process by ``1 / rate_per_second``."""

    def __init__(
        self,
        rate_per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second doit être strictement positif.")
        self.rate_per_second = rate_per_second
        self._interval = 1.0 / rate_per_second
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _gate(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        return self._lock

    async def acquire(self) -> None:
        """Wait until a call may be made, then book the slot."""
        async with self._gate():
            if self._last is not None:
                wait = self._last + self._interval - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last = self._clock()


_limiter: AsyncRateLimiter | None = None


def get_rate_limiter(
    rate_per_second: float = GRDF_ADICT_RATE_PER_SECOND,
) -> AsyncRateLimiter:
    """The process-wide limiter, rebuilt when the configured rate changes."""
    global _limiter
    if _limiter is None or _limiter.rate_per_second != rate_per_second:
        _limiter = AsyncRateLimiter(rate_per_second)
    return _limiter


def reset_rate_limiter_for_tests() -> None:
    global _limiter
    _limiter = None
