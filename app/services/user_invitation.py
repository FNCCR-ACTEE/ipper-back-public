"""User invitation service: queue invitation emails on the worker."""

import asyncio
import logging

from app.constants.email import BREVO_TEMPLATE_INVITATION
from app.core.settings import Settings
from app.enums.email_queue_result import EmailQueueResultEnum
from app.schemas.user_invitation import (
    UserInvitationBatchResponse,
    UserInvitationCreate,
)
from app.services.transactional_email import queue_transactional_email


logger = logging.getLogger(__name__)


async def send_invitation_email(
    settings: Settings,
    data: UserInvitationCreate,
    inviter_nom: str,
    inviter_prenom: str,
) -> EmailQueueResultEnum:
    """Queue the invitation email of one user on the worker.

    Delivery itself happens later in the worker: the result says whether the
    job was accepted by the queue, nothing about Brevo.
    """
    return await queue_transactional_email(
        to_email=data.email,
        template_id=BREVO_TEMPLATE_INVITATION,
        params={
            "inviter_nom": inviter_nom,
            "inviter_prenom": inviter_prenom,
            "login_url": f"{settings.front_url}/login",
        },
    )


async def send_invitation_emails_batch(
    settings: Settings,
    emails: list[str],
    inviter_nom: str,
    inviter_prenom: str,
) -> UserInvitationBatchResponse:
    """Queue one invitation email per address, listing the refused ones.

    ``gather`` keeps the order of ``emails``, so each result is paired with
    its address: the ones the connector refused go to ``failed_emails``.
    """
    results = await asyncio.gather(
        *(
            send_invitation_email(
                settings, UserInvitationCreate(email=email), inviter_nom, inviter_prenom
            )
            for email in emails
        )
    )
    failed_emails = [
        email
        for email, result in zip(emails, results, strict=True)
        if not result.is_queued
    ]
    return UserInvitationBatchResponse(
        total=len(emails),
        queued=len(emails) - len(failed_emails),
        failed_emails=failed_emails,
    )
