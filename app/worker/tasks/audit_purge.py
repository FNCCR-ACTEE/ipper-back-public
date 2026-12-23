"""Daily purge of the technical audit logs and of the rate-limit counters.

``audit_http_log`` and ``audit_sql_log`` are technical monitoring data: they
grow with every call and only matter for a few weeks of debugging, so rows
older than ``AUDIT_LOG_RETENTION_DAYS`` are deleted every night, by batches
of ``AUDIT_PURGE_BATCH_SIZE`` rows committed one by one (see
:mod:`app.services.audit.retention`). The rate-limit windows of the partner
API (``partner_rate_limit_window``) are never read again after their minute:
they are kept one day for inspection, then dropped.

``audit_activity`` is the business audit trail and is never purged. A key's
``last_used_at`` lives on the key itself, so a purge never changes what the
admin screens show.

Each run logs and returns the number of rows deleted per table. The cron is
evaluated in UTC by Procrastinate.
"""

from datetime import UTC, datetime, timedelta
import logging

from procrastinate import RetryStrategy

from app.core.settings import get_audit_settings
from app.services import partner_rate_limit
from app.services.audit import (
    http as audit_http,
    sql as audit_sql,
)
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

AUDIT_PURGE_QUEUE = "audit_purge"
AUDIT_PURGE_LOCK = "audit-purge"


@procrastinate_app.periodic(
    cron=get_audit_settings().purge_cron,
    queueing_lock=AUDIT_PURGE_LOCK,
)
@procrastinate_app.task(
    queue=AUDIT_PURGE_QUEUE,
    retry=RetryStrategy(max_attempts=3, exponential_wait=60),
)
async def purge_audit_logs(*, timestamp: int) -> dict:
    """Delete the technical audit logs past the retention and the rate-limit
    windows older than a day.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    settings = get_audit_settings()
    now = datetime.now(UTC)
    log_cutoff = now - timedelta(days=settings.log_retention_days)
    window_cutoff = now - partner_rate_limit.WINDOW_RETENTION
    session_factory = require_session_factory()

    async with session_factory() as session:
        http_logs = await audit_http.delete_old_http_logs(
            session, log_cutoff, settings.purge_batch_size
        )
        sql_logs = await audit_sql.delete_old_sql_logs(
            session, log_cutoff, settings.purge_batch_size
        )
        windows = await partner_rate_limit.delete_windows_before(session, window_cutoff)

    result = {
        "http_logs": http_logs,
        "sql_logs": sql_logs,
        "rate_limit_windows": windows,
    }
    logger.info(
        "Audit purge finished: %d HTTP log(s), %d SQL log(s) older than %d day(s) "
        "and %d rate-limit window(s) deleted",
        http_logs,
        sql_logs,
        settings.log_retention_days,
        windows,
    )
    return result
