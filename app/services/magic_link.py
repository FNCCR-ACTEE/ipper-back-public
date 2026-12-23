"""Magic link login service (review apps POC).

ProConnect rejects wildcard callback URLs, so ephemeral review apps cannot
complete an OAuth login. The magic link flow emails a short-lived scoped JWT
to an existing account; consuming it creates the same application session as
a ProConnect login. Stateless by design: the link stays replayable until it
expires — accepted POC limitation, the hardened version belongs to the
review-apps industrialization ticket.

The token is minted on the worker, not here: see ``send_magic_link``. Only a
user id transits through the job queue, so the credential is never persisted.
"""

import logging

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import CryptographySettings, Settings
from app.enums.login_methode import LoginMethodeEnum
from app.exceptions.auth import MagicLinkInvalidError
from app.exceptions.base import BaseError
from app.models.user import User
from app.schemas.authentication import AuthResponse
from app.schemas.session import RequestMetadata
from app.services.authentication import create_session_for_user
from app.services.organisme_exclu import get_organisme_exclu
from app.services.user import get_user_by_email, get_user_by_id
from app.utils.jwt import decode_magic_link_token
from app.worker.tasks.magic_link_task import send_magic_link


logger = logging.getLogger(__name__)

#: Environments where the magic link login must never work, flag or not.
_BLOCKED_ENVIRONMENTS = {
    "ademe-integration",
    "ademe-recette",
    "ademe-preproduction",
    "ademe-production",
}


def _ensure_magic_link_available(settings: Settings) -> None:
    if not settings.magic_link_enabled or settings.environment in _BLOCKED_ENVIRONMENTS:
        raise HTTPException(
            status_code=403,
            detail="Magic link login is not available on this environment.",
        )


async def handle_magic_link_request(
    email: str,
    db: AsyncSession,
    settings: Settings,
) -> None:
    """Email a magic login link to an existing account.

    Unknown emails are silently ignored and the email is only queued on the
    worker: the route answers a uniform 202 either way, so neither the response
    nor its timing can be used to enumerate accounts.
    """
    _ensure_magic_link_available(settings)

    user: User | None = await get_user_by_email(email, db)
    if user is None:
        logger.info("Magic link requested for an unknown email, ignoring")
        return

    try:
        await send_magic_link.defer_async(user_id=str(user.id))
    except Exception:
        logger.exception("Failed to queue the magic link email")


async def handle_magic_link_consume(
    token: str,
    db: AsyncSession,
    settings: Settings,
    session_crypto: CryptographySettings,
    metadata: RequestMetadata,
) -> AuthResponse:
    """Exchange a magic link token for a regular application session."""
    _ensure_magic_link_available(settings)

    try:
        payload = decode_magic_link_token(token, session_crypto)
        user: User = await get_user_by_id(user_id=payload["sub"], db=db)
    except BaseError:
        raise MagicLinkInvalidError()

    # Same generic error as an unknown user: a deactivated account must not be
    # able to log in, and the response must not reveal why the link is refused.
    if not user.is_active:
        logger.info("Magic link refused: user %s is inactive", user.id)
        raise MagicLinkInvalidError()

    # Organisations of the exclusion list have no access to IPPER (IS-2154).
    if await get_organisme_exclu(db, user.proconnect_siret) is not None:
        logger.info("Magic link refused: user %s is on the exclusion list", user.id)
        raise MagicLinkInvalidError()

    return await create_session_for_user(
        user, db, session_crypto, metadata, methode=LoginMethodeEnum.magic_link
    )
