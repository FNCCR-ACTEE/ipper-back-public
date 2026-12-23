"""Periodic synchronizations of the address referentiel.

``sync_referentiel_adresse_periodic`` merges the national BAN file with the
BDNB address table and applies only what changed to ``referentiel_adresse``;
``sync_referentiel_adresse_bdnb_periodic`` reloads the BDNB source table
(``referentiel_adresse_bdnb``). The whole logic lives in the shared service
functions, so the manual admin endpoints and the CLI run the same passes.

Both share the ``referentiel-adresse-sync`` lock with each other and with the
manual admin triggers: one pass at a time, whatever the worker concurrency.
Each enabled run records an ``admin_task_run`` row with no triggering user and
stores the service result on it — those rows are the watermark the next run
compares its source with (BAN ETag, BDNB millésime).

Retry policy: only transient failures are retried — a transport error, a
compression stream the download cut, a transient database write error, and a
refusal of the source server that a later attempt may not get again (a 5xx or
a 429). Anything else — a 404/410 on a stale archive URL, a circuit breaker, a
configuration refusal — fails the job at once: another attempt would read the
same file again.

The strategy counts retries, not attempts: ``max_attempts=3`` is the first
run and up to three retries, ten minutes apart. Each run records its own
``admin_task_run`` row, so the attempts stay visible in the run history.
"""

from collections.abc import Awaitable, Callable
import logging
from typing import Any
import zlib

import httpx
from procrastinate import RetryStrategy
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_rnb_referentiel_settings
from app.exceptions.referentiel import (
    ReferentielSyncTransientError,
    ReferentielWriteTransientError,
)
from app.services import (
    bdnb_adresse as bdnb_adresse_service,
    referentiel_adresse_sync as referentiel_adresse_sync_service,
)
import app.services.admin_task as admin_task_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

REFERENTIEL_ADRESSE_SYNC_QUEUE = "referentiel-adresse-sync"
REFERENTIEL_ADRESSE_SYNC_LOCK = "referentiel-adresse-sync"

REFERENTIEL_ADRESSE_SYNC_RETRY = RetryStrategy(
    max_attempts=3,
    wait=600,
    retry_exceptions=[
        httpx.TransportError,
        zlib.error,
        ReferentielWriteTransientError,
        ReferentielSyncTransientError,
    ],
)


def _is_transient_status(status_code: int) -> bool:
    """Whether a status refusal of the source server may succeed on a retry.

    A 5xx and an explicit rate limit do; any other status — a 404/410 on a
    stale archive URL — would fail again.
    """
    return status_code == 429 or status_code >= 500


async def _run_recorded(
    task_name: str,
    call: Callable[[AsyncSession], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run one pass through the shared admin task run recorder.

    A status refusal of the source server is classified for the retry policy:
    a 5xx or a 429 is raised as :class:`ReferentielSyncTransientError`, which
    the task retries; any other status keeps its ``httpx.HTTPStatusError`` and
    fails the job at once. The run row is already recorded with the original
    error, so the failure keeps the source's own message.
    """
    session_factory = require_session_factory()
    async with session_factory() as session:
        try:
            return await admin_task_service.run_recorded_task(session, task_name, call)
        except httpx.HTTPStatusError as error:
            if not _is_transient_status(error.response.status_code):
                raise
            raise ReferentielSyncTransientError(str(error)) from error


@procrastinate_app.periodic(
    cron=get_rnb_referentiel_settings().ban_sync_cron,
    lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
    queueing_lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
)
@procrastinate_app.task(
    queue=REFERENTIEL_ADRESSE_SYNC_QUEUE,
    retry=REFERENTIEL_ADRESSE_SYNC_RETRY,
)
async def sync_referentiel_adresse_periodic(*, timestamp: int) -> dict[str, Any]:
    """Merge the BAN file with the BDNB table and apply the diff.

    ``timestamp`` is injected by the Procrastinate periodic scheduler. A
    disabled sync is a silent no-op and records no run.
    """
    if not get_rnb_referentiel_settings().ban_sync_enabled:
        logger.info("Address referentiel sync is disabled (BAN_SYNC_ENABLED=false)")
        return {"enabled": False}

    result = await _run_recorded(
        referentiel_adresse_sync_service.TASK_NAME,
        referentiel_adresse_sync_service.sync_referentiel_adresse,
    )
    logger.info("Address referentiel periodic sync finished: %s", result)
    return result


@procrastinate_app.periodic(
    cron=get_rnb_referentiel_settings().bdnb_sync_cron,
    lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
    queueing_lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
)
@procrastinate_app.task(
    queue=REFERENTIEL_ADRESSE_SYNC_QUEUE,
    retry=REFERENTIEL_ADRESSE_SYNC_RETRY,
)
async def sync_referentiel_adresse_bdnb_periodic(*, timestamp: int) -> dict[str, Any]:
    """Reload the BDNB address source table, unless the archive is unchanged.

    ``timestamp`` is injected by the Procrastinate periodic scheduler. A
    disabled sync is a silent no-op and records no run.
    """
    if not get_rnb_referentiel_settings().bdnb_sync_enabled:
        logger.info(
            "BDNB address referentiel sync is disabled (BDNB_SYNC_ENABLED=false)"
        )
        return {"enabled": False}

    result = await _run_recorded(
        bdnb_adresse_service.TASK_NAME,
        bdnb_adresse_service.sync_bdnb_adresse,
    )
    logger.info("BDNB address referentiel periodic sync finished: %s", result)
    return result
