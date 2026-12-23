"""Periodic referential synchronization of the ``adresse`` table.

``sync_adresses_periodic`` runs the same reference-driven sync as the
``sync_adresses`` admin task (shared service function in
``app.services.adresse``): refresh every address referenced by a site or
bâtiment from the referentiel tables, then prune unreferenced rows older than
the cleanup grace period.

The queueing and execution locks are shared by scheduled, manual and chained
runs, so those runs cannot overlap. Failures queue a delayed replacement
explicitly instead of using Procrastinate's automatic retry: a retry returning
to ``todo`` while its replacement holds the queueing lock would violate the
unique index and strand both jobs. An unreadable referentiel aborts the run
before any write.
"""

import logging
import time

from procrastinate.exceptions import AlreadyEnqueued

from app.core.settings import get_rnb_referentiel_settings
from app.services import adresse as adresse_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

ADRESSE_SYNC_QUEUE = "adresse_sync"
ADRESSE_SYNC_LOCK = "adresse-sync"
ADRESSE_SYNC_MAX_ATTEMPTS = 3
ADRESSE_SYNC_RETRY_BASE_SECONDS = 60


@procrastinate_app.periodic(
    cron=get_rnb_referentiel_settings().adresse_sync_cron,
    lock=ADRESSE_SYNC_LOCK,
    queueing_lock=ADRESSE_SYNC_LOCK,
)
@procrastinate_app.task(queue=ADRESSE_SYNC_QUEUE)
async def sync_adresses_periodic(*, timestamp: int, attempt: int = 0) -> dict:
    """Synchronize referenced addresses with ``referentiel_adresse`` and prune
    unreferenced rows.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    ``attempt`` counts explicit replacements, not Procrastinate retries.
    """
    try:
        session_factory = require_session_factory()
        async with session_factory() as session:
            result = await adresse_service.sync_adresses(session)
    except Exception:
        if attempt + 1 < ADRESSE_SYNC_MAX_ATTEMPTS:
            try:
                await defer_sync_adresses(
                    timestamp=timestamp,
                    attempt=attempt + 1,
                    schedule_in_seconds=ADRESSE_SYNC_RETRY_BASE_SECONDS * 2**attempt,
                )
            except Exception:
                logger.exception(
                    "Could not queue the replacement adresse sync after attempt %s",
                    attempt + 1,
                )
        raise

    logger.info("Adresse periodic sync finished: %s", result)
    return result


async def defer_sync_adresses(
    *,
    timestamp: int | None = None,
    attempt: int | None = None,
    schedule_in_seconds: int = 0,
) -> tuple[int, bool]:
    """Return ``(job_id, already_pending)`` for the cache refresh."""
    if attempt is None:
        attempt = 0
    configured = sync_adresses_periodic.configure(
        lock=ADRESSE_SYNC_LOCK,
        queueing_lock=ADRESSE_SYNC_LOCK,
        schedule_in={"seconds": schedule_in_seconds},
    )
    for _ in range(2):
        try:
            job_id = await configured.defer_async(
                timestamp=int(time.time()) if timestamp is None else timestamp,
                attempt=attempt,
            )
            return job_id, False
        except AlreadyEnqueued:
            jobs = await procrastinate_app.job_manager.list_jobs_async(
                queueing_lock=ADRESSE_SYNC_LOCK, status="todo"
            )
            existing = next((job for job in jobs if _is_adresse_cache_job(job)), None)
            if existing is not None:
                return existing.id, True
    raise RuntimeError("Could not identify or queue the adresse cache refresh")


def _is_adresse_cache_job(job) -> bool:
    if job.task_name == sync_adresses_periodic.name:
        return True
    return (
        job.task_name == "app.worker.tasks.admin_task.run_admin_task"
        and job.task_kwargs.get("task_name") == "sync_adresses"
    )


async def _latest_adresse_cache_job():
    jobs = await procrastinate_app.job_manager.list_jobs_async(
        queueing_lock=ADRESSE_SYNC_LOCK
    )
    return max(
        (job for job in jobs if _is_adresse_cache_job(job)),
        key=lambda job: job.id,
        default=None,
    )


async def adresse_cache_refresh_succeeded() -> bool:
    """Return whether the latest cache job in creation order succeeded."""
    latest = await _latest_adresse_cache_job()
    return latest is not None and latest.status == "succeeded"
