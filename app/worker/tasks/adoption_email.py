"""Daily sweep of the adoption emails (J+5, J+14, inactivity reminder).

Scheduling: Procrastinate evaluates periodic crons in UTC with no timezone
support, so the cron fires hourly and the task only acts on the configured
Europe/Paris weekday morning slot (``AdoptionEmailSettings``): the slot stays
stable in local time across DST, and nothing is sent on a Friday afternoon or
during the weekend. What was due meanwhile leaves on the next slot.

Failure handling: a user whose Brevo send fails gets no history row and is
picked up again by the next run. ``lock`` keeps two runs from overlapping, so
a user cannot be served twice by concurrent sweeps. The admin on-demand run
(``POST /admin/adoption-emails/send``) takes the same lock and skips the slot
check only.

The eligibility rules live in :mod:`app.services.adoption_email`.
"""

from datetime import UTC, datetime

from app.core.settings import get_adoption_email_settings
from app.services.adoption_email import (
    ADOPTION_EMAIL_LOCK,
    is_send_slot,
    run_adoption_emails,
)
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory
from app.worker.tasks.email_task import EMAIL_QUEUE


@procrastinate_app.periodic(cron="0 * * * *", queueing_lock=ADOPTION_EMAIL_LOCK)
@procrastinate_app.task(queue=EMAIL_QUEUE, lock=ADOPTION_EMAIL_LOCK)
async def send_adoption_emails_daily(*, timestamp: int) -> dict:
    """Send the adoption emails due at this slot.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    now = datetime.fromtimestamp(timestamp, tz=UTC)
    if not is_send_slot(now, get_adoption_email_settings().adoption_email_send_hour):
        return {"skipped": "off_schedule"}

    session_factory = require_session_factory()
    async with session_factory() as session:
        return await run_adoption_emails(session, now=now)
