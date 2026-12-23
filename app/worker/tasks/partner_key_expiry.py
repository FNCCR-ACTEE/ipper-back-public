"""J-30 expiry reminder for partner API keys.

Once a day, every active key expiring within the next
``PARTNER_KEY_EXPIRY_REMINDER_DAYS`` days that has not been reminded yet gets
one reminder email, then is stamped (``partner.expiry_reminder_sent_at``) so it
is never reminded twice. Keys without expiry, revoked or already expired are
ignored. A key already renewed is still reminded: the email itself says to
ignore it in that case.

Recipients: the active admins of the owner OP for a collectivité key; the
creator for an internal key. The fallback mailbox
(``PartnerKeySettings.expiry_reminder_fallback_email``) steps in when the
creator has no active account any more or the OP has no active admin.

Failure handling: the key is stamped as soon as one recipient accepted the
send, so a partially failed fan-out cannot re-send to the others the next
day; a fully failed one is left unstamped and retried by the next run.
"""

from datetime import UTC, datetime, timedelta
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.email import BREVO_TEMPLATE_CLE_API_EXPIRATION_J30
from app.core.constants import (
    FRONT_ACCES_DISTANTS_PATH,
    FRONT_ADMIN_CLES_API_PATH,
    PARTNER_KEY_EXPIRY_REMINDER_DAYS,
)
from app.core.settings import (
    get_email_settings,
    get_partner_key_settings,
    get_settings,
)
from app.models.partner import Partner
from app.services.user_role import get_active_admins_by_op_id
from app.utils.brevo_email import get_brevo_email_service
from app.utils.date import format_date_fr
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory
from app.worker.tasks.email_task import EMAIL_QUEUE


logger = logging.getLogger(__name__)

PARTNER_KEY_EXPIRY_LOCK = "partner-key-expiry-reminder"

PARIS_TZ = ZoneInfo("Europe/Paris")


def _reminder_link(partner: Partner, front_url: str) -> str:
    """Screen the email button opens: the OP's tab, or the super admin screen."""
    if partner.owner_op_id is None:
        return f"{front_url}{FRONT_ADMIN_CLES_API_PATH}"
    return f"{front_url}{FRONT_ACCES_DISTANTS_PATH.format(op_id=partner.owner_op_id)}"


async def _recipients(
    session: AsyncSession, partner: Partner, fallback_email: str
) -> list[str]:
    """Who gets the reminder for this key (never empty)."""
    if partner.owner_op_id is not None:
        admins = await get_active_admins_by_op_id(session, partner.owner_op_id)
        emails = [admin.email for admin in admins if admin.email]
    else:
        creator = partner.created_by_user
        emails = (
            [creator.email]
            if creator is not None and creator.is_active and creator.email
            else []
        )
    if not emails:
        logger.info(
            "Expiry reminder for key %s falls back to %s: no eligible recipient",
            partner.id,
            fallback_email,
        )
        return [fallback_email]
    return emails


@procrastinate_app.periodic(
    cron=get_partner_key_settings().expiry_reminder_cron,
    queueing_lock=PARTNER_KEY_EXPIRY_LOCK,
)
@procrastinate_app.task(queue=EMAIL_QUEUE)
async def send_partner_key_expiry_reminders(*, timestamp: int) -> dict:
    """Daily sweep: remind once every active key expiring within 30 days.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    if not get_email_settings().brevo_api_key:
        logger.info("Skipping key expiry reminders: Brevo disabled (no BREVO_API_KEY)")
        return {"skipped": "brevo_disabled"}

    fallback_email = get_partner_key_settings().expiry_reminder_fallback_email
    front_url = get_settings().front_url
    service = get_brevo_email_service()
    session_factory = require_session_factory()
    now = datetime.now(UTC)
    horizon = now + timedelta(days=PARTNER_KEY_EXPIRY_REMINDER_DAYS)
    reminded = 0
    failed = 0

    async with session_factory() as session:
        stmt = (
            select(Partner)
            .options(selectinload(Partner.created_by_user))
            .where(
                Partner.revoked_at.is_(None),
                Partner.expiry_reminder_sent_at.is_(None),
                Partner.expires_at.is_not(None),
                Partner.expires_at > now,
                Partner.expires_at <= horizon,
            )
            .order_by(Partner.expires_at, Partner.id)
        )
        partners = (await session.execute(stmt)).scalars().all()

        for partner in partners:
            params = {
                "cle_nom": partner.name,
                "date_expiration": format_date_fr(
                    partner.expires_at.astimezone(PARIS_TZ).date()
                ),
                "lien": _reminder_link(partner, front_url),
            }
            accepted = 0
            for to_email in await _recipients(session, partner, fallback_email):
                if await service.send_template(
                    to_email=to_email,
                    template_id=BREVO_TEMPLATE_CLE_API_EXPIRATION_J30,
                    params=params,
                ):
                    accepted += 1
                else:
                    logger.warning(
                        "Expiry reminder send failed for key %s to %s",
                        partner.id,
                        to_email,
                    )
            if accepted == 0:
                # Left unstamped: the next run retries this key.
                failed += 1
                continue
            partner.expiry_reminder_sent_at = datetime.now(UTC)
            await session.commit()
            reminded += 1

    logger.info(
        "Key expiry reminders finished: %d key(s) reminded, %d failed", reminded, failed
    )
    return {"reminded": reminded, "failed": failed}
