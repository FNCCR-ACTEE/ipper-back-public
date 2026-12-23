"""Personal MCP keys: lifecycle (create, list, revoke) and authentication.

The person-side counterpart of ``app/services/partner.py``. A key represents
its owner: authenticating a key yields the owner's ``UserResponse`` (roles
included), so the regular permission engine applies downstream.

Who may do what:
- create a key: any account holding a global IPPER role (the MCP server is
  reserved to the internal team) — always for oneself;
- list / revoke: one's own keys; every key for ``ipper_admin`` (global
  ``administration.delete``), e.g. to cut an access during an incident.
"""

from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_settings
from app.enums.mcp_key_status import McpKeyStatusEnum
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.mcp_key import (
    McpAccessDeniedError,
    McpKeyAdminRequiredError,
    McpKeyAlreadyRevokedError,
    McpKeyExpiredError,
    McpKeyInvalidError,
    McpKeyNotFoundError,
    McpKeyRevokedError,
    McpKeyUserInactiveError,
)
from app.models.user_mcp_key import UserMcpKey
from app.schemas.mcp_key import McpKeyCreate, McpKeyCreateResponse, McpKeyResponse
from app.schemas.user import UserResponse
from app.services.permission import has_global_ipper_access, is_allowed
from app.services.user import (
    load_principal,
)
from app.utils.api_key import generate_api_key, hash_api_key


logger = logging.getLogger(__name__)

# Every MCP key starts with this, followed by the environment name, so a key
# pasted in a client configuration is recognisable at a glance
# (``ipper_mcp_ademe-recette_a1b2c3d4_<secret>``).
MCP_KEY_PREFIX_BASE = "ipper_mcp"

# Only refresh last_used_at when the previous value is older than this, to
# avoid a DB write on every single tool call.
_LAST_USED_THROTTLE_SECONDS = 60


def key_prefix_for_environment(environment: str) -> str:
    """Prefix of the keys generated on *environment* (``ipper_mcp_<environment>``)."""
    return f"{MCP_KEY_PREFIX_BASE}_{environment}"


def compute_status(key: UserMcpKey) -> McpKeyStatusEnum:
    """Derive the lifecycle status from the revocation and expiration dates."""
    if key.revoked_at is not None:
        return McpKeyStatusEnum.revoked
    if key.expires_at is not None and key.expires_at <= datetime.now(UTC):
        return McpKeyStatusEnum.expired
    return McpKeyStatusEnum.active


def to_response(key: UserMcpKey) -> McpKeyResponse:
    return McpKeyResponse(
        id=key.id,
        user_id=key.user_id,
        name=key.name,
        key_prefix=key.key_prefix,
        status=compute_status(key),
        expires_at=key.expires_at,
        revoked_at=key.revoked_at,
        revoked_by_user_id=key.revoked_by_user_id,
        last_used_at=key.last_used_at,
        created_at=key.created_at,
        updated_at=key.updated_at,
    )


def is_mcp_admin(user: UserResponse) -> bool:
    """True iff the user may list and revoke other users' keys (``ipper_admin``)."""
    return is_allowed(user, None, PermissionEnum.delete, ModuleEnum.administration)


def assert_can_create_key(user: UserResponse) -> None:
    """The MCP server is reserved to the internal team: a global role is required."""
    if not has_global_ipper_access(user):
        raise McpAccessDeniedError()


def assert_can_manage_key(user: UserResponse, key: UserMcpKey) -> None:
    """One manages one's own keys; ``ipper_admin`` manages every key."""
    if key.user_id != user.id and not is_mcp_admin(user):
        raise McpKeyAdminRequiredError()


async def create_mcp_key(
    db: AsyncSession, user_id: UUID, data: McpKeyCreate
) -> McpKeyCreateResponse:
    """Create a key for *user_id* and return it once with its plaintext secret."""
    prefix = key_prefix_for_environment(get_settings().environment)
    full_key, key_prefix, key_hash = generate_api_key(prefix)

    key = UserMcpKey(
        user_id=user_id,
        name=data.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        expires_at=data.expires_at,
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)

    logger.info(f"Created MCP key {key.id} (prefix={key_prefix}) for user {user_id}")

    return McpKeyCreateResponse(**to_response(key).model_dump(), key=full_key)


async def list_mcp_keys(db: AsyncSession, user_id: UUID | None) -> list[McpKeyResponse]:
    """List keys (metadata only), newest first; ``user_id=None`` lists every key."""
    query = select(UserMcpKey)
    if user_id is not None:
        query = query.where(UserMcpKey.user_id == user_id)
    query = query.order_by(UserMcpKey.created_at.desc())
    result = await db.execute(query)
    return [to_response(key) for key in result.scalars().all()]


async def get_mcp_key_or_404(db: AsyncSession, mcp_key_id: UUID) -> UserMcpKey:
    result = await db.execute(select(UserMcpKey).where(UserMcpKey.id == mcp_key_id))
    key = result.scalar_one_or_none()
    if key is None:
        raise McpKeyNotFoundError(mcp_key_id)
    return key


async def revoke_mcp_key(
    db: AsyncSession, key: UserMcpKey, revoked_by_user_id: UUID
) -> McpKeyResponse:
    """Revoke a key (re-revoking raises 409)."""
    if key.revoked_at is not None:
        raise McpKeyAlreadyRevokedError()

    key.revoked_at = datetime.now(UTC)
    key.revoked_by_user_id = revoked_by_user_id
    await db.commit()
    await db.refresh(key)

    logger.info(f"Revoked MCP key {key.id} by user {revoked_by_user_id}")

    return to_response(key)


async def get_mcp_key_by_hash(db: AsyncSession, key_hash: str) -> UserMcpKey | None:
    """Fetch a key by its hash for authentication (status not enforced)."""
    result = await db.execute(select(UserMcpKey).where(UserMcpKey.key_hash == key_hash))
    return result.scalar_one_or_none()


async def touch_last_used_at(db: AsyncSession, key: UserMcpKey) -> None:
    """Best-effort, throttled update of ``last_used_at`` on the given session."""
    now = datetime.now(UTC)
    if (
        key.last_used_at is not None
        and (now - key.last_used_at).total_seconds() < _LAST_USED_THROTTLE_SECONDS
    ):
        return
    try:
        await db.execute(
            update(UserMcpKey).where(UserMcpKey.id == key.id).values(last_used_at=now)
        )
        await db.commit()
    except Exception:  # nosec B110 — never fail a call over a usage timestamp
        await db.rollback()
        # Loud enough to notice a database issue, since the call itself succeeds.
        logger.warning(
            "Failed to update last_used_at for MCP key %s", key.id, exc_info=True
        )


def check_key_usable(
    key: UserMcpKey, user: UserResponse, has_global_role: bool, now: datetime
) -> None:
    """The rules that make a presented key usable, with no database access.

    Checked in this order, each raising its own error: the key must not be
    revoked nor expired, its owner must be active and not pending, and must
    still hold a global IPPER role. A key therefore stops working as soon as
    its owner is deactivated or loses the role, without waiting for an
    explicit revocation.
    """
    if key.revoked_at is not None:
        raise McpKeyRevokedError()
    if key.expires_at is not None and key.expires_at <= now:
        raise McpKeyExpiredError()
    if not user.is_active or user.is_pending:
        raise McpKeyUserInactiveError()
    if not has_global_role:
        raise McpAccessDeniedError()


async def authenticate_mcp_key(
    db: AsyncSession, raw_key: str
) -> tuple[UserMcpKey, UserResponse]:
    """Resolve a presented key to its owner, re-checking the account on every call.

    Loads the key, its owner and the roles, then applies :func:`check_key_usable`.
    """
    if not raw_key or not raw_key.strip():
        raise McpKeyInvalidError()

    key = await get_mcp_key_by_hash(db, hash_api_key(raw_key.strip()))
    if key is None:
        raise McpKeyInvalidError()

    principal = await load_principal(key.user_id, db)
    check_key_usable(
        key, principal, has_global_ipper_access(principal), datetime.now(UTC)
    )

    await touch_last_used_at(db, key)
    return key, principal
