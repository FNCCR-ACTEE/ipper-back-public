"""Procrastinate worker entrypoint.

Run with ``python -m app.worker.run`` (this is the command used by the
``worker`` service in ``docker-compose.yml``).

It initialises the shared async database engine first so tasks can use
``app.db.database.db.session_factory``, then opens the Procrastinate connector
and runs the worker until the process receives a termination signal.

Before consuming the queue it reaps the jobs left in ``doing`` by a previous
worker that died mid-execution (see ``app.services.worker_job``): those jobs
would otherwise hold their ``lock``/``queueing_lock`` forever.
"""

import asyncio
import logging
import time

import sentry_sdk

from app.core.logging_config import setup_logging
from app.core.sentry import setup_sentry
from app.core.settings import get_procrastinate_settings
from app.db.database import close_postgres_connection, connect_to_postgres
from app.services import worker_job as worker_job_service
from app.services.referentiel import check_referentiel_ready
from app.worker.app import procrastinate_app
from app.worker.tasks.dju_refresh import bootstrap_dju_refresh


logger = logging.getLogger(__name__)


async def _reap_stalled_jobs() -> None:
    """Reap jobs orphaned by a crashed worker, without blocking the startup.

    Best-effort: a reaping failure (e.g. a transient database hiccup) must
    not prevent the worker from starting — the stalled jobs would simply
    keep blocking their locks until the next restart.
    """
    try:
        reaped = await worker_job_service.reap_stalled_jobs()
    except Exception:
        logger.exception("Stalled-job reaping failed at worker startup")
        return
    if reaped:
        logger.warning(
            "Reaped %d stalled job(s) left by previous workers: %s",
            len(reaped),
            ", ".join(str(job_id) for job_id in reaped),
        )


async def _bootstrap_dju_refresh() -> None:
    """Queue a DJU refresh when none ever succeeded (first start, or a first
    run killed by a redeploy), without blocking the startup: a failure here
    only delays the referential to the next 5th."""
    try:
        await bootstrap_dju_refresh(timestamp=int(time.time()))
    except Exception:
        logger.exception("DJU refresh bootstrap failed at worker startup")


async def _run() -> None:
    settings = get_procrastinate_settings()
    try:
        # Inside the ``try``: a failed connection probe still creates the
        # engine, which the ``finally`` below disposes.
        await connect_to_postgres()
        # A worker whose referentiel tables are empty would work on nothing:
        # same guard as the API.
        await check_referentiel_ready()
        async with procrastinate_app.open_async():
            # Before fetching anything: the current worker has no running job,
            # and live workers of a scaled deployment keep heartbeating, so a
            # stalled job can only come from a dead worker.
            await _reap_stalled_jobs()
            await _bootstrap_dju_refresh()
            logger.info(
                "Procrastinate worker started (concurrency=%s)", settings.concurrency
            )
            await procrastinate_app.run_worker_async(concurrency=settings.concurrency)
    finally:
        # Also reached when the startup guard refuses to boot: the pool opened
        # just above is disposed instead of being abandoned with the process.
        await close_postgres_connection()


def main() -> None:
    setup_logging()
    # Initialize Sentry so task failures are reported. Procrastinate logs job
    # errors with ``logger.exception`` (ERROR level), which the Sentry logging
    # integration turns into issues — without this init the worker is a
    # monitoring blind spot.
    setup_sentry()
    try:
        asyncio.run(_run())
    finally:
        # Give the SDK a chance to send pending events (e.g. the last failed
        # job) before the process exits, including on SIGTERM-driven shutdown.
        sentry_sdk.flush(timeout=5)


if __name__ == "__main__":
    main()
