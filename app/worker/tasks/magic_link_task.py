"""Magic-link email Procrastinate task.

The magic link carries a scoped JWT that is, on its own, enough to open a full
application session. Procrastinate persists task arguments in the ``args``
column of ``procrastinate_jobs``, so a ready-made link handed to a job — at
defer time or through a second ``send_email`` job — would write that credential
to the database and keep it there long after the job succeeded.

This task therefore receives only the ``user_id``, mints the token at execution
time and calls Brevo itself instead of re-deferring: the credential lives in
process memory only, and the queue row holds an identifier, never a secret.

A side benefit of minting late: the 15-minute TTL starts when the email is
actually built, so a backlogged worker cannot deliver an already-stale link.

On ``ENVIRONMENT=local`` only, the link is written to the worker logs instead of
being emailed: the local accounts are fictitious (@example.org), and a developer
reads the link with ``make flogs-worker``. Every other environment emails it.
"""

import logging
import uuid

from sqlalchemy import select

from app.constants.email import BREVO_TEMPLATE_MAGIC_LINK
from app.core.settings import get_cryptography_settings, get_settings
from app.models.user import User
from app.utils.jwt import create_magic_link_token
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory
from app.worker.tasks.email_task import (
    EMAIL_QUEUE,
    EMAIL_RETRY_STRATEGY,
    send_template_or_raise,
)


logger = logging.getLogger(__name__)

#: The only environment where the link is logged instead of emailed.
LOCAL_ENVIRONMENT = "local"


@procrastinate_app.task(queue=EMAIL_QUEUE, retry=EMAIL_RETRY_STRATEGY)
async def send_magic_link(*, user_id: str) -> dict:
    """Mint a magic-link token for a user and send the email carrying it.

    Eligibility is checked at execution time, like the other user-scoped
    tasks: a user who disappeared or was deactivated between the request and
    the execution is a silent no-op (consuming the link would be refused
    anyway). A failed Brevo call raises so Procrastinate retries, which
    re-mints a fresh token rather than replaying an expired one.
    """
    session_factory = require_session_factory()
    async with session_factory() as session:
        stmt = select(User).where(
            User.id == uuid.UUID(user_id), User.is_active.is_(True)
        )
        user = (await session.execute(stmt)).scalar_one_or_none()
        if user is None:
            logger.info("Magic link skipped: user %s is inactive or not found", user_id)
            return {"user_id": user_id, "status": "ineligible"}
        to_email = user.email
        prenom = user.prenom or ""

    settings = get_settings()
    token = create_magic_link_token(user_id, get_cryptography_settings())
    magic_link_url = f"{settings.front_url}/magic-link?token={token}"

    if settings.environment == LOCAL_ENVIRONMENT:
        logger.info("Magic link for %s (local only): %s", to_email, magic_link_url)
        return {"user_id": user_id, "status": "logged"}

    sent = await send_template_or_raise(
        to_email=to_email,
        template_id=BREVO_TEMPLATE_MAGIC_LINK,
        params={"prenom": prenom, "email": to_email, "magic_link_url": magic_link_url},
    )
    if not sent:
        return {"user_id": user_id, "status": "brevo_disabled"}
    return {"user_id": user_id, "status": "email_sent"}
