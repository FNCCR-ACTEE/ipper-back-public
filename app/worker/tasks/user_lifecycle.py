"""User-lifecycle Procrastinate tasks.

Implements the J+1 welcome reminder from the ticket: one day after signup, a
single email is sent to each registered user who is eligible.

Eligibility is re-evaluated at execution time (not at defer time):
- the account is ``active``;
- the user belongs to at least one OP (a ``user_op_role`` row with a non-null
  ``op_id``).

The task relies on the shared async session factory (``app.db.database.db``),
which the worker initialises at startup (see ``app.worker.run``).
"""

import logging
import uuid

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select

from app.constants.email import BREVO_TEMPLATE_RAPPEL_CONNEXION_J1
from app.models.user import User
from app.models.user_role import UserRole
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory
from app.worker.tasks.email_task import send_email


logger = logging.getLogger(__name__)

USER_LIFECYCLE_QUEUE = "user-lifecycle"


@procrastinate_app.task(queue=USER_LIFECYCLE_QUEUE)
async def send_welcome_reminder(*, user_id: str) -> dict:
    """J+1 after signup: send a login-reminder email to an eligible user.

    Eligible = the account is active AND belongs to at least one OP (a
    ``user_op_role`` row with a non-null ``op_id``). Ineligible users (inactive,
    without an OP role, or deleted) are a silent no-op.

    Idempotent: the email is deferred under a per-user ``queueing_lock`` so a
    retried reminder cannot enqueue a duplicate email.
    """
    session_factory = require_session_factory()
    async with session_factory() as session:
        stmt = select(User).where(
            User.id == uuid.UUID(user_id),
            User.is_active.is_(True),
            User.id.in_(select(UserRole.user_id).where(UserRole.op_id.is_not(None))),
        )
        user = (await session.execute(stmt)).scalar_one_or_none()
        if user is None:
            logger.info(
                "Welcome reminder skipped: user %s is ineligible or not found", user_id
            )
            return {"user_id": user_id, "status": "ineligible"}
        prenom = user.prenom or ""
        to_email = user.email

    try:
        await send_email.configure(
            queueing_lock=f"welcome-reminder-{user_id}"
        ).defer_async(
            to_email=to_email,
            template_id=BREVO_TEMPLATE_RAPPEL_CONNEXION_J1,
            params={"prenom": prenom},
        )
    except AlreadyEnqueued:
        logger.info("Welcome reminder email already queued for user %s", user_id)
        return {"user_id": user_id, "status": "email_already_queued"}

    return {"user_id": user_id, "status": "email_queued"}
