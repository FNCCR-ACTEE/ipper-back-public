"""Queue transactional emails on the Procrastinate worker.

Transactional emails leave through the ``send_email`` task (queue ``emails``):
the worker retries a failed Brevo call and the job survives an API restart,
which neither a FastAPI ``BackgroundTasks`` nor a synchronous call guarantees.
The one exception is the magic link, which has its own task because its payload
must not be persisted as job arguments (see ``app.worker.tasks.magic_link_task``). Queueing happens inside the HTTP request, so it must never make
the request fail: a connector outage is logged and reported as ``failed``.
"""

import logging
from typing import Any

from procrastinate.exceptions import AlreadyEnqueued

from app.enums.email_queue_result import EmailQueueResultEnum
from app.worker.tasks.email_task import send_email


logger = logging.getLogger(__name__)


async def queue_transactional_email(
    *,
    to_email: str,
    template_id: int,
    params: dict[str, Any],
    queueing_lock: str | None = None,
) -> EmailQueueResultEnum:
    """Defer one Brevo template email to the worker, never raising.

    ``queueing_lock`` makes the defer idempotent: while a job holding the same
    lock is still queued, a second defer is dropped and reported as
    ``already_queued`` — the email is still on its way, which is why it is kept
    distinct from ``failed`` (connector unavailable, nothing queued).
    """
    try:
        await send_email.configure(queueing_lock=queueing_lock).defer_async(
            to_email=to_email,
            template_id=template_id,
            params=params,
        )
    except AlreadyEnqueued:
        logger.info(
            "Email (template %s) to %s already queued under lock %s",
            template_id,
            to_email,
            queueing_lock,
        )
        return EmailQueueResultEnum.already_queued
    except Exception:
        logger.exception(
            "Failed to queue email (template %s) to %s", template_id, to_email
        )
        return EmailQueueResultEnum.failed
    return EmailQueueResultEnum.queued
