"""Authentication of a presented MCP key against the database, no mocks."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import RoleEnum
from app.exceptions.mcp_key import (
    McpAccessDeniedError,
    McpKeyExpiredError,
    McpKeyInvalidError,
    McpKeyRevokedError,
    McpKeyUserInactiveError,
)
from app.mcp.auth import CLAIM_MCP_KEY_ID, CLAIM_USER, McpKeyVerifier
from app.models.user import User
from app.models.user_mcp_key import UserMcpKey
from app.models.user_role import UserRole
from app.schemas.mcp_key import McpKeyCreate
from app.services.mcp_key import authenticate_mcp_key, create_mcp_key

from tests.factory.user import UserFactory


@pytest.fixture
async def owner(integration_db_session: AsyncSession) -> User:
    """An active account holding the global ipper_admin role."""
    user = await UserFactory.create(
        session=integration_db_session,
        email="mcp-owner@test.fr",
        is_active=True,
        is_pending=False,
    )
    integration_db_session.add(
        UserRole(user_id=user.id, role=RoleEnum.ipper_admin, op_id=None)
    )
    await integration_db_session.commit()
    return user


@pytest.fixture
async def raw_key(integration_db_session: AsyncSession, owner: User) -> str:
    """The plaintext of a key created for ``owner``."""
    created = await create_mcp_key(
        integration_db_session, owner.id, McpKeyCreate(name="Claude Code — test")
    )
    return created.key


async def _stored_key(db: AsyncSession, owner: User) -> UserMcpKey:
    result = await db.execute(select(UserMcpKey).where(UserMcpKey.user_id == owner.id))
    return result.scalar_one()


@pytest.mark.asyncio
async def test_valid_key_returns_its_owner_and_records_the_usage(
    integration_db_session, owner, raw_key
):
    # GIVEN a freshly created key
    # WHEN it is presented (with the whitespace a header may carry)
    key, principal = await authenticate_mcp_key(integration_db_session, f" {raw_key} ")

    # THEN the owner is resolved with the global role, and the usage is recorded
    assert key.user_id == owner.id
    assert principal.id == owner.id
    assert "global" in principal.roles
    stored = await _stored_key(integration_db_session, owner)
    assert stored.last_used_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("presented", ["", "   ", "ipper_mcp_local_00000000_not-a-key"])
async def test_empty_or_unknown_key_is_refused(
    integration_db_session, raw_key, presented
):
    # GIVEN an empty value or a key that was never issued
    # WHEN it is presented
    # THEN it is refused as invalid
    with pytest.raises(McpKeyInvalidError):
        await authenticate_mcp_key(integration_db_session, presented)


@pytest.mark.asyncio
async def test_revoked_key_is_refused(integration_db_session, owner, raw_key):
    # GIVEN a key revoked by its owner
    stored = await _stored_key(integration_db_session, owner)
    stored.revoked_at = datetime.now(UTC)
    stored.revoked_by_user_id = owner.id
    await integration_db_session.commit()

    # WHEN it is presented
    # THEN it is refused as revoked
    with pytest.raises(McpKeyRevokedError):
        await authenticate_mcp_key(integration_db_session, raw_key)


@pytest.mark.asyncio
async def test_expired_key_is_refused(integration_db_session, owner, raw_key):
    # GIVEN a key past its expiry date
    stored = await _stored_key(integration_db_session, owner)
    stored.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await integration_db_session.commit()

    # WHEN it is presented
    # THEN it is refused as expired
    with pytest.raises(McpKeyExpiredError):
        await authenticate_mcp_key(integration_db_session, raw_key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{"is_active": False}, {"is_pending": True}],
    ids=["deactivated", "pending"],
)
async def test_key_of_a_deactivated_or_pending_account_is_refused(
    integration_db_session, owner, raw_key, change
):
    # GIVEN a valid key whose owner was deactivated or put back to pending
    for field, value in change.items():
        setattr(owner, field, value)
    await integration_db_session.commit()

    # WHEN it is presented
    # THEN it is refused without waiting for a revocation
    with pytest.raises(McpKeyUserInactiveError):
        await authenticate_mcp_key(integration_db_session, raw_key)


@pytest.mark.asyncio
async def test_key_of_an_account_that_lost_its_global_role_is_refused(
    integration_db_session, owner, raw_key
):
    # GIVEN a valid key whose owner no longer holds any global role
    await integration_db_session.execute(
        delete(UserRole).where(UserRole.user_id == owner.id)
    )
    await integration_db_session.commit()

    # WHEN it is presented
    # THEN access is denied
    with pytest.raises(McpAccessDeniedError):
        await authenticate_mcp_key(integration_db_session, raw_key)


@pytest.fixture
def verifier(integration_db_session: AsyncSession) -> McpKeyVerifier:
    """The FastMCP verifier working on the test session."""

    @asynccontextmanager
    async def session_factory():
        yield integration_db_session

    return McpKeyVerifier(session_factory=session_factory)


@pytest.mark.asyncio
async def test_verifier_refuses_an_unknown_key_without_a_token(
    verifier, raw_key, caplog
):
    # GIVEN a key that was never issued
    # WHEN FastMCP verifies the bearer token
    token = await verifier.verify_token("ipper_mcp_local_00000000_not-a-key")

    # THEN no access token is issued (401 for the client) and the reason is logged
    assert token is None
    assert any("MCP key refused" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_verifier_issues_a_token_carrying_the_owner(verifier, owner, raw_key):
    # GIVEN a valid key
    # WHEN FastMCP verifies the bearer token
    token = await verifier.verify_token(raw_key)

    # THEN the token identifies the owner and the key for the rest of the call
    assert token is not None
    assert token.client_id == str(owner.id)
    assert token.claims[CLAIM_USER]["email"] == owner.email
    assert token.claims[CLAIM_MCP_KEY_ID]
    assert token.expires_at is None
