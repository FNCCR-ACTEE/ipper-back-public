"""Monthly refresh of the degree-day referential (``app.services.dju_refresh``).

Scheduled on the 5th of each month at 05:00 UTC: Météo-France refreshes the
consolidated ``previous`` files around the 1st and the ``latest`` files
daily, so the month just closed is complete by then. A monthly job needs no
local-time guard (the hour does not matter).

First run: ``bootstrap_dju_refresh`` is called by the worker at startup and
defers the task immediately when no ``refresh_dju`` job has ever succeeded
and none is waiting or running, so a fresh database gets its referential,
its station assignments and its factors without waiting for the 5th, and a
first run killed by a redeploy (reaped as failed) or out of retries is
queued again at the next start. The queueing lock (one waiting job) and the
execution lock (one running job) are shared by the periodic schedule, the
bootstrap and the manual command: one refresh at a time, whatever the
worker concurrency.

Retries: five attempts ten minutes apart, enough for a short IGN or
Météo-France outage; past that, the bootstrap of the next worker start or
``make refresh-dju`` queues a new one.
"""

import logging

from procrastinate import RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued

from app.services import dju_refresh as dju_refresh_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

DJU_REFRESH_QUEUE = "dju_refresh"
DJU_REFRESH_LOCK = "dju-refresh"
DJU_REFRESH_CRON = "0 5 5 * *"


DJU_REFRESH_RETRY_ATTEMPTS = 5
DJU_REFRESH_RETRY_WAIT_SECONDS = 600


@procrastinate_app.periodic(
    cron=DJU_REFRESH_CRON, lock=DJU_REFRESH_LOCK, queueing_lock=DJU_REFRESH_LOCK
)
@procrastinate_app.task(
    queue=DJU_REFRESH_QUEUE,
    retry=RetryStrategy(
        max_attempts=DJU_REFRESH_RETRY_ATTEMPTS, wait=DJU_REFRESH_RETRY_WAIT_SECONDS
    ),
)
async def refresh_dju(*, timestamp: int) -> dict:
    """Bootstrap if needed, refresh the actual degree-days from Météo-France,
    reconcile the past year, recompute the site factors.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    session_factory = require_session_factory()
    async with session_factory() as session:
        result = await dju_refresh_service.refresh_dju(session)
    logger.info("DJU refresh finished: %s", result)
    return result


SETTLED_STATUSES = frozenset({"succeeded", "todo", "doing"})


async def has_succeeded_or_pending() -> bool:
    """True when a ``refresh_dju`` job succeeded, is waiting or is running:
    failed jobs alone (out of retries, or reaped after a worker death)
    do not count, so the startup bootstrap queues a new one."""
    jobs = await procrastinate_app.job_manager.list_jobs_async(task=refresh_dju.name)
    return any(job.status in SETTLED_STATUSES for job in jobs)


async def defer_dju_refresh(*, timestamp: int) -> bool:
    """Queue one refresh now; ``False`` when one is already queued."""
    try:
        await refresh_dju.configure(
            lock=DJU_REFRESH_LOCK, queueing_lock=DJU_REFRESH_LOCK
        ).defer_async(timestamp=timestamp)
    except AlreadyEnqueued:
        return False
    return True


async def bootstrap_dju_refresh(*, timestamp: int) -> bool:
    """Defer the first refresh when none ever succeeded and none is pending
    (worker startup)."""
    if await has_succeeded_or_pending():
        return False
    deferred = await defer_dju_refresh(timestamp=timestamp)
    if deferred:
        logger.info("No DJU refresh ever succeeded: a refresh is queued")
    return deferred
