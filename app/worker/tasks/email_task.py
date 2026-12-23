"""Generic email-sending Procrastinate task.

Sends a single Brevo transactional template. A failed send raises so
Procrastinate retries with exponential backoff. When the Brevo service is
disabled (empty ``BREVO_API_KEY``, e.g. local dev), the task no-ops instead of
raising, so it does not exhaust its retries against a permanently unavailable
service.

IMPORTANT — un job ``succeeded`` signifie "délégué à Brevo" (HTTP 201), PAS
"reçu par le destinataire". Brevo n'accuse ici que l'acceptation ; la
délivrance réelle est asynchrone et peut échouer *après coup* sans que l'API le
signale — notamment si le ``template_id`` pointe sur un template **inactif**
côté Brevo (l'appel est accepté puis l'envoi tombe en erreur, invisible ici).
Pour savoir si un mail est réellement parti, il faut consulter l'activité Brevo
(UI / Events API / webhooks) : le suivi de la délivrance n'est pas persisté
côté IPPER dans ce périmètre.
"""

import logging
from typing import Any

from procrastinate import RetryStrategy

from app.core.settings import get_email_settings
from app.exceptions.email import EmailSendError
from app.utils.brevo_email import get_brevo_email_service
from app.worker.app import procrastinate_app


logger = logging.getLogger(__name__)

EMAIL_QUEUE = "emails"


#: Retry policy shared by every task sending a Brevo template directly.
EMAIL_RETRY_STRATEGY = RetryStrategy(max_attempts=5, exponential_wait=5)


async def send_template_or_raise(
    *,
    to_email: str,
    template_id: int,
    params: dict[str, Any],
) -> bool:
    """Send one Brevo template, raising on failure so the caller task retries.

    Shared by every email task: ``send_email`` for params that are safe to
    persist as job arguments, and the tasks that must build their payload at
    execution time (see ``magic_link_task``). Returns ``False`` without raising
    when the Brevo service is disabled.
    """
    # A disabled service (empty BREVO_API_KEY) is a benign no-op, not a failure:
    # raising here would exhaust the retries in keyless local/dev environments.
    if not get_email_settings().brevo_api_key:
        logger.info(
            "Skipping email (template %s to %s): Brevo disabled (no BREVO_API_KEY)",
            template_id,
            to_email,
        )
        return False

    sent = await get_brevo_email_service().send_template(
        to_email=to_email,
        template_id=template_id,
        params=params,
    )
    if not sent:
        raise EmailSendError(
            f"Brevo send failed for {to_email} (template {template_id})"
        )
    return True


@procrastinate_app.task(queue=EMAIL_QUEUE, retry=EMAIL_RETRY_STRATEGY)
async def send_email(
    *,
    to_email: str,
    template_id: int,
    params: dict[str, Any],
) -> dict:
    """Send a single transactional email through a Brevo template.

    Retries up to 5 times with exponential backoff (5s, 25s, 125s, ...) on a
    genuine send failure. Idempotency for "send once" semantics is the caller's
    job: defer with a ``queueing_lock`` (see ``user_lifecycle`` tasks).
    """
    if not await send_template_or_raise(
        to_email=to_email, template_id=template_id, params=params
    ):
        return {
            "to_email": to_email,
            "template_id": template_id,
            "skipped": "brevo_disabled",
        }
    return {"to_email": to_email, "template_id": template_id, "sent": True}
