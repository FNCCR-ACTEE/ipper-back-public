"""OAuth authorizations of the MCP clients: record, list, revoke, check.

The durable side of a connection between an assistant and an IPPER account
(see :class:`~app.models.user_mcp_authorization.UserMcpAuthorization`). The
OAuth server of the MCP endpoint (``app/mcp/oauth.py``) records one when it
issues tokens to a client and checks it on every call; the API lists and
revokes them.

Who may do what:
- list / revoke: one's own authorizations; every authorization for
  ``ipper_admin`` (global ``administration.delete``), e.g. to cut an access
  during an incident.
"""

from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.audit import ENTITY_MCP_AUTHORIZATION
from app.enums.mcp_authorization_status import McpAuthorizationStatusEnum
from app.exceptions.mcp_authorization import (
    McpAuthorizationAdminRequiredError,
    McpAuthorizationAlreadyRevokedError,
    McpAuthorizationNotFoundError,
    McpAuthorizationRevokedError,
)
from app.models.user_mcp_authorization import UserMcpAuthorization
from app.schemas.mcp_authorization import McpAuthorizationResponse
from app.schemas.user import UserResponse
from app.services.audit.helper import log_update_audit
from app.services.mcp_key import is_mcp_admin


logger = logging.getLogger(__name__)

# Only refresh last_used_at when the previous value is older than this, to
# avoid a DB write on every single tool call.
_LAST_USED_THROTTLE_SECONDS = 60
# The name a client declares at registration is free text with no limit
# upstream: keep what fits a label (the audit actor label is String(255)).
MCP_CLIENT_NAME_MAX_CHARS = 100


def compute_status(
    authorization: UserMcpAuthorization,
) -> McpAuthorizationStatusEnum:
    """Derive the lifecycle status from the revocation date."""
    if authorization.revoked_at is not None:
        return McpAuthorizationStatusEnum.revoked
    return McpAuthorizationStatusEnum.active


def to_response(authorization: UserMcpAuthorization) -> McpAuthorizationResponse:
    """Build the response; ``authorization.user`` must be loaded."""
    user = authorization.user
    full_name = f"{user.prenom or ''} {user.nom or ''}".strip()
    return McpAuthorizationResponse(
        id=authorization.id,
        user_id=authorization.user_id,
        user_email=user.email,
        user_name=full_name or None,
        client_id=authorization.client_id,
        client_name=authorization.client_name,
        scopes=list(authorization.scopes),
        status=compute_status(authorization),
        last_authorized_at=authorization.last_authorized_at,
        last_used_at=authorization.last_used_at,
        revoked_at=authorization.revoked_at,
        revoked_by_user_id=authorization.revoked_by_user_id,
        created_at=authorization.created_at,
        updated_at=authorization.updated_at,
    )


def assert_can_manage_authorization(
    user: UserResponse, authorization: UserMcpAuthorization
) -> None:
    """One manages one's own authorizations; ``ipper_admin`` manages every one."""
    if authorization.user_id != user.id and not is_mcp_admin(user):
        raise McpAuthorizationAdminRequiredError()


def bounded_client_name(client_name: str | None) -> str | None:
    """The declared name of a client, trimmed and capped; ``None`` when blank."""
    if not client_name:
        return None
    return client_name.strip()[:MCP_CLIENT_NAME_MAX_CHARS] or None


def check_authorization_usable(
    authorization: UserMcpAuthorization | None, issued_at: datetime | None = None
) -> None:
    """The rule that makes a presented token usable, with no database access.

    The authorization behind the token must exist, not be revoked, and the
    token must have been issued after the last revocation (``reauthorized_at``).
    A missing row (user deleted, row lost) refuses the token like a revocation.
    """
    if authorization is None or authorization.revoked_at is not None:
        raise McpAuthorizationRevokedError()
    if (
        issued_at is not None
        and authorization.reauthorized_at is not None
        and issued_at < authorization.reauthorized_at
    ):
        raise McpAuthorizationRevokedError()


def effective_scopes(
    authorization: UserMcpAuthorization, token_scopes: list[str]
) -> list[str]:
    """What a token may do: its scopes, within those of the current authorization.

    A token issued with ``ecriture`` loses it once the client is authorized
    again with ``lecture`` only.
    """
    return [scope for scope in token_scopes if scope in authorization.scopes]


async def get_authorization(
    db: AsyncSession, user_id: UUID, client_id: str
) -> UserMcpAuthorization | None:
    """The authorization of *client_id* for *user_id*, whatever its status."""
    result = await db.execute(
        select(UserMcpAuthorization).where(
            UserMcpAuthorization.user_id == user_id,
            UserMcpAuthorization.client_id == client_id,
        )
    )
    return result.scalar_one_or_none()


async def record_authorization(
    db: AsyncSession,
    *,
    user_id: UUID,
    client_id: str,
    client_name: str | None,
    scopes: list[str],
) -> UserMcpAuthorization:
    """Record that *user_id* authorized *client_id*, lifting an earlier revocation.

    Called by the OAuth server when it issues tokens to the client. The same
    client authorized again (new login, new scopes) updates its row.
    """
    now = datetime.now(UTC)
    authorization = await get_authorization(db, user_id, client_id)
    if authorization is None:
        authorization = UserMcpAuthorization(user_id=user_id, client_id=client_id)
        db.add(authorization)
    elif authorization.revoked_at is not None:
        # Tokens issued before the revocation stay refused.
        authorization.reauthorized_at = now
    authorization.client_name = bounded_client_name(client_name)
    authorization.scopes = list(scopes)
    authorization.last_authorized_at = now
    authorization.revoked_at = None
    authorization.revoked_by_user_id = None
    await db.commit()
    await db.refresh(authorization)
    logger.info(
        "MCP OAuth authorization %s recorded for user %s and client %s",
        authorization.id,
        user_id,
        client_id,
    )
    return authorization


async def list_authorizations(
    db: AsyncSession, user_id: UUID | None
) -> list[McpAuthorizationResponse]:
    """List authorizations, most recently authorized first; ``None`` lists every one."""
    query = select(UserMcpAuthorization).options(
        selectinload(UserMcpAuthorization.user)
    )
    if user_id is not None:
        query = query.where(UserMcpAuthorization.user_id == user_id)
    query = query.order_by(UserMcpAuthorization.last_authorized_at.desc())
    result = await db.execute(query)
    return [to_response(authorization) for authorization in result.scalars().all()]


async def get_authorization_or_404(
    db: AsyncSession, authorization_id: UUID
) -> UserMcpAuthorization:
    result = await db.execute(
        select(UserMcpAuthorization)
        .options(selectinload(UserMcpAuthorization.user))
        .where(UserMcpAuthorization.id == authorization_id)
    )
    authorization = result.scalar_one_or_none()
    if authorization is None:
        raise McpAuthorizationNotFoundError(authorization_id)
    return authorization


async def revoke_authorization(
    db: AsyncSession, authorization: UserMcpAuthorization, revoked_by_user_id: UUID
) -> McpAuthorizationResponse:
    """Revoke an authorization (re-revoking raises 409); ``user`` must be loaded."""
    if authorization.revoked_at is not None:
        raise McpAuthorizationAlreadyRevokedError()

    authorization.revoked_at = datetime.now(UTC)
    authorization.revoked_by_user_id = revoked_by_user_id
    await db.commit()
    await db.refresh(authorization)

    logger.info(
        "Revoked MCP OAuth authorization %s by user %s",
        authorization.id,
        revoked_by_user_id,
    )
    response = to_response(authorization)
    await log_update_audit(
        entity_type=ENTITY_MCP_AUTHORIZATION,
        entity_id=authorization.id,
        entity_name=(
            f"{response.client_name or response.client_id} "
            f"({response.user_name or response.user_email})"
        ),
        old_values={"status": McpAuthorizationStatusEnum.active},
        new_values={
            "status": McpAuthorizationStatusEnum.revoked,
            "revoked_at": authorization.revoked_at,
        },
    )
    return response


async def touch_last_used_at(
    db: AsyncSession, authorization: UserMcpAuthorization
) -> None:
    """Best-effort, throttled update of ``last_used_at`` on the given session."""
    now = datetime.now(UTC)
    if (
        authorization.last_used_at is not None
        and (now - authorization.last_used_at).total_seconds()
        < _LAST_USED_THROTTLE_SECONDS
    ):
        return
    try:
        await db.execute(
            update(UserMcpAuthorization)
            .where(UserMcpAuthorization.id == authorization.id)
            .values(last_used_at=now)
        )
        await db.commit()
    except Exception:  # nosec B110 — never fail a call over a usage timestamp
        await db.rollback()
        # Loud enough to notice a database issue, since the call itself succeeds.
        logger.warning(
            "Failed to update last_used_at for MCP OAuth authorization %s",
            authorization.id,
            exc_info=True,
        )
