"""Periodic drain of the external data diffs to the referentiel data.

``drain_external_diffs_periodic`` applies the ``adresse``/``rnb``/``parcelle``
rows of the ``data_diff`` inbox to the merged ``referentiel_*`` tables of the
main database. The whole logic lives in the shared service function
``app.services.data_diff.external.drain_external_diffs``.

Both locks are the ones the manual ``POST /admin/data-diff/external/drain``
endpoint takes: the *queueing* lock stops the scheduler from queuing a second
pass while one waits, and the *execution* lock (Procrastinate only enforces a
queueing lock on ``todo`` jobs) stops a cron tick from joining a pass that is
already running. The manual endpoint additionally checks the running job
before queuing — same pattern as ``POST /admin/adresses/sync``. The task exits
immediately when the queue is empty, which is what makes the hourly cron cheap.

The pass is bounded by ``DATA_DIFF_EXTERNAL_BUDGET_SECONDS`` (50 min by
default, below the one-hour period): a backlog is drained a slice per hour
instead of one long uninterrupted run.

Retry policy: only ``ReferentielWriteTransientError`` (a statement timeout, a
deadlock, a connection error) is retried, and the batch it failed on is given
back to the queue first, so a retry resumes at the same row. A configuration
failure (missing table or privilege) or a permanent one fails the job at once:
it needs an operator, not another attempt.
"""

import logging

from procrastinate import RetryStrategy

from app.core.settings import get_rnb_referentiel_settings
from app.exceptions.referentiel import ReferentielWriteTransientError
from app.services.data_diff import external as external_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

DATA_DIFF_EXTERNAL_QUEUE = "data-diff-external"
DATA_DIFF_EXTERNAL_LOCK = "data-diff-external"

#: Only infrastructure failures are retried: a missing GRANT or a permanent
#: refusal must surface as a failed job, not as three identical attempts.
DATA_DIFF_EXTERNAL_RETRY = RetryStrategy(
    max_attempts=3,
    exponential_wait=60,
    retry_exceptions=[ReferentielWriteTransientError],
)


@procrastinate_app.periodic(
    cron=get_rnb_referentiel_settings().data_diff_external_cron,
    # ``queueing_lock`` stops the scheduler from queuing a second pass while
    # one waits, ``lock`` stops a *running* pass from being joined by another
    # (the queueing lock only covers `todo` jobs).
    queueing_lock=DATA_DIFF_EXTERNAL_LOCK,
    lock=DATA_DIFF_EXTERNAL_LOCK,
)
@procrastinate_app.task(
    queue=DATA_DIFF_EXTERNAL_QUEUE,
    retry=DATA_DIFF_EXTERNAL_RETRY,
)
async def drain_external_diffs_periodic(*, timestamp: int) -> dict:
    """Apply the pending external diffs, within the run budget.

    ``timestamp`` is injected by the Procrastinate periodic scheduler. Returns
    the run counters, also logged once per run; the task is a no-op (with
    zeroed counters) when the drain is disabled.
    """
    session_factory = require_session_factory()

    async with session_factory() as session:
        result = await external_service.drain_external_diffs(session)

    if result["enabled"]:
        logger.info("External data-diff periodic drain finished: %s", result)
    return result
