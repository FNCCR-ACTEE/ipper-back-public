"""« Proposer un administrateur »: queue one email per address.

No role is ever granted here: a person who already has an IPPER account is
told to ask the CSM for the admin role, a person without one is sent to the
account creation where the role is chosen. The emails leave through the
Procrastinate worker like the colleague invitations. Each queued email is
recorded (who, which address, when) so every member of the OP can see the
propositions already sent.
"""

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.email import (
    BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT,
    BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE,
)
from app.core.settings import EmailSettings, Settings
from app.enums.email_queue_result import EmailQueueResultEnum
from app.exceptions.admin_proposition import AdminPropositionOpHasAdminError
from app.models.admin_proposition import AdminProposition
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.schemas.admin_proposition import (
    AdminPropositionBatchResponse,
    AdminPropositionPersonneResponse,
    AdminPropositionResponse,
)
from app.schemas.pagination import ListResponse
from app.schemas.user import UserResponse
from app.services.transactional_email import queue_transactional_email
from app.services.user_role import get_active_admins_by_op_id


logger = logging.getLogger(__name__)


async def get_existing_account_emails(
    db: AsyncSession, emails: list[str]
) -> dict[str, str | None]:
    """Lower-cased addresses of ``emails`` that belong to a user row, with the
    first name of the account (the email greets the person by it).

    A pending account (ProConnect login done, first connection not finished)
    counts as existing: it will ask the CSM like any other account. The
    comparison ignores case, addresses are typed by hand. One query for the
    whole batch: the session is shared, lookups must not run concurrently.
    """
    keys = {email.lower() for email in emails}
    if not keys:
        return {}
    stmt = select(func.lower(User.email), User.prenom).where(
        func.lower(User.email).in_(keys)
    )
    result = await db.execute(stmt)
    return {email: prenom for email, prenom in result.all()}


def _dedupe_emails(emails: list[str]) -> list[str]:
    """Keep the first spelling of each address, case ignored, order kept."""
    seen: set[str] = set()
    unique: list[str] = []
    for email in emails:
        key = email.lower()
        if key not in seen:
            seen.add(key)
            unique.append(email)
    return unique


async def send_admin_proposition_email(
    settings: Settings,
    email_settings: EmailSettings,
    *,
    email: str,
    account_exists: bool,
    op: OrganismePublic,
    proposer: UserResponse,
    recipient_prenom: str | None = None,
) -> EmailQueueResultEnum:
    """Queue the proposition email matching the situation of one address.

    ``recipient_prenom`` is the first name of the existing account, used by the
    greeting of the « compte existant » template (empty when unknown).

    The result says whether the job was accepted by the queue, nothing about
    Brevo (delivery happens later in the worker).
    """
    params: dict[str, object] = {
        "proposeur_prenom": proposer.prenom or "",
        "proposeur_nom": proposer.nom or "",
        "op_nom": op.nom,
    }
    if account_exists:
        template_id = BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
        params["self_proposal"] = email.lower() == proposer.email.lower()
        params["csm_email"] = email_settings.csm_email_address
        params["destinataire_prenom"] = recipient_prenom or ""
    else:
        template_id = BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE
        params["signup_url"] = f"{settings.front_url.rstrip('/')}/login"
    result = await queue_transactional_email(
        to_email=email, template_id=template_id, params=params
    )
    # Persisted trace of who asked to email whom: the route is open to every
    # member of the OP and targets free addresses.
    logger.info(
        "Admin proposition: proposer=%s op=%s email=%s template=%s result=%s",
        proposer.id,
        op.id,
        email,
        template_id,
        result.value,
    )
    return result


async def send_admin_proposition_emails_batch(
    db: AsyncSession,
    settings: Settings,
    email_settings: EmailSettings,
    *,
    emails: list[str],
    op: OrganismePublic,
    proposer: UserResponse,
) -> AdminPropositionBatchResponse:
    """Queue one proposition per distinct address, listing the refused ones.

    ``gather`` keeps the order of the addresses, so each result is paired with
    its email: the ones the connector refused go to ``failed_emails``. Every
    queued address is recorded, in one commit; a refused one is not, the caller
    retries it.

    Raises:
        AdminPropositionOpHasAdminError: the OP already has a direct
            administrator (one inherited from a parent OP does not count),
            nothing is queued
    """
    if await get_active_admins_by_op_id(db, op.id, direct_only=True):
        raise AdminPropositionOpHasAdminError(op.id)
    unique_emails = _dedupe_emails(emails)
    existing = await get_existing_account_emails(db, unique_emails)
    results = await asyncio.gather(
        *(
            send_admin_proposition_email(
                settings,
                email_settings,
                email=email,
                account_exists=email.lower() in existing,
                op=op,
                proposer=proposer,
                recipient_prenom=existing.get(email.lower()),
            )
            for email in unique_emails
        )
    )
    failed_emails = [
        email
        for email, result in zip(unique_emails, results, strict=True)
        if not result.is_queued
    ]
    failed_keys = set(failed_emails)
    queued_emails = [email for email in unique_emails if email not in failed_keys]
    if queued_emails:
        db.add_all(
            AdminProposition(op_id=op.id, proposed_by_id=proposer.id, email=email)
            for email in queued_emails
        )
        await db.commit()
    return AdminPropositionBatchResponse(
        total=len(unique_emails),
        queued=len(unique_emails) - len(failed_emails),
        failed_emails=failed_emails,
    )


async def get_admin_propositions(
    db: AsyncSession, op_id: str
) -> ListResponse[AdminPropositionResponse]:
    """Return every proposition sent for an OP, newest first.

    Args:
        db: Database session
        op_id: SIREN of the OP

    Returns:
        The propositions with their author, not paginated: the front decides
        how many it shows.
    """
    stmt = (
        select(AdminProposition)
        .where(AdminProposition.op_id == op_id)
        .options(selectinload(AdminProposition.proposed_by))
        .order_by(AdminProposition.created_at.desc(), AdminProposition.id)
    )
    propositions = (await db.scalars(stmt)).all()
    items = [
        AdminPropositionResponse(
            email=proposition.email,
            created_at=proposition.created_at,
            proposed_by=(
                AdminPropositionPersonneResponse(
                    nom=proposition.proposed_by.nom,
                    prenom=proposition.proposed_by.prenom,
                )
                if proposition.proposed_by
                else None
            ),
        )
        for proposition in propositions
    ]
    return ListResponse[AdminPropositionResponse](items=items, total=len(items))
