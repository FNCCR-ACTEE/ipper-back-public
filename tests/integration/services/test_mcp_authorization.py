"""Lifecycle of the OAuth authorizations of the MCP clients against the database, no mocks."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.mcp_authorization_status import McpAuthorizationStatusEnum
from app.exceptions.mcp_authorization import (
    McpAuthorizationAlreadyRevokedError,
    McpAuthorizationNotFoundError,
    McpAuthorizationRevokedError,
)
from app.models.user import User
from app.services.mcp_authorization import (
    check_authorization_usable,
    get_authorization,
    get_authorization_or_404,
    list_authorizations,
    record_authorization,
    revoke_authorization,
    touch_last_used_at,
)

from tests.factory.user import UserFactory


CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
CLAUDE_WEB = "https://claude.ai/oauth/mcp-oauth-client-metadata"


@pytest.fixture
async def owner(integration_db_session: AsyncSession) -> User:
    return await UserFactory.create(
        session=integration_db_session,
        email="mcp-oauth-owner@test.fr",
        prenom="Owen",
        nom="Owner",
        is_active=True,
        is_pending=False,
    )


@pytest.fixture
async def other_user(integration_db_session: AsyncSession) -> User:
    return await UserFactory.create(
        session=integration_db_session,
        email="mcp-oauth-other@test.fr",
        is_active=True,
        is_pending=False,
    )


@pytest.mark.asyncio
async def test_recording_an_authorization_creates_its_row(
    integration_db_session, owner
):
    # GIVEN a user who never authorized any client
    # WHEN the OAuth server records the authorization of Claude Code
    authorization = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture", "ecriture"],
    )

    # THEN the row carries the client, the scopes and the authorization time
    assert authorization.client_name == "Claude Code"
    assert authorization.scopes == ["lecture", "ecriture"]
    assert authorization.revoked_at is None
    assert authorization.last_authorized_at is not None
    check_authorization_usable(authorization)


@pytest.mark.asyncio
async def test_the_declared_client_name_is_bounded(integration_db_session, owner):
    # GIVEN a client registered with an oversized, padded name (free text upstream)
    # WHEN its authorization is recorded
    authorization = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="  " + "x" * 300 + "  ",
        scopes=["lecture"],
    )

    # THEN the stored name is trimmed and capped, so the audit label fits its column
    assert authorization.client_name == "x" * 100


@pytest.mark.asyncio
async def test_authorizing_the_same_client_again_reuses_the_row_and_lifts_the_revocation(
    integration_db_session, owner
):
    # GIVEN an authorization of Claude Code that was revoked
    first = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )
    await revoke_authorization(integration_db_session, first, owner.id)
    with pytest.raises(McpAuthorizationRevokedError):
        check_authorization_usable(first)

    # WHEN the user authorizes Claude Code again, with more scopes
    again = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture", "ecriture"],
    )

    # THEN the same row is active again with the new scopes, and the tokens
    # issued before the revocation stay refused
    assert again.id == first.id
    assert again.revoked_at is None
    assert again.revoked_by_user_id is None
    assert again.scopes == ["lecture", "ecriture"]
    assert again.reauthorized_at is not None
    with pytest.raises(McpAuthorizationRevokedError):
        check_authorization_usable(again, again.reauthorized_at - timedelta(seconds=1))
    check_authorization_usable(again, again.reauthorized_at)
    assert len(await list_authorizations(integration_db_session, owner.id)) == 1


@pytest.mark.asyncio
async def test_a_first_authorization_sets_no_validity_floor(
    integration_db_session, owner
):
    # GIVEN a client never revoked
    # WHEN it is authorized twice (a second computer, say)
    await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )
    again = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )

    # THEN the tokens of the first computer keep working
    assert again.reauthorized_at is None


@pytest.mark.asyncio
async def test_listing_returns_ones_own_authorizations_or_every_one(
    integration_db_session, owner, other_user
):
    # GIVEN authorizations of two users
    await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )
    await record_authorization(
        integration_db_session,
        user_id=other_user.id,
        client_id=CLAUDE_WEB,
        client_name="Claude",
        scopes=["lecture"],
    )

    # WHEN the owner's list and the global list are built
    mine = await list_authorizations(integration_db_session, owner.id)
    everyone = await list_authorizations(integration_db_session, None)

    # THEN the owner sees their own row with their identity, the admin sees both
    assert [item.client_name for item in mine] == ["Claude Code"]
    assert mine[0].user_email == owner.email
    assert mine[0].user_name == "Owen Owner"
    assert mine[0].status is McpAuthorizationStatusEnum.active
    assert {item.client_id for item in everyone} == {CLAUDE_CODE, CLAUDE_WEB}


@pytest.mark.asyncio
async def test_revoking_twice_is_a_conflict(
    integration_db_session, owner, other_user, monkeypatch
):
    # GIVEN an active authorization, and the activity journal watched
    audit = AsyncMock()
    monkeypatch.setattr("app.services.mcp_authorization.log_update_audit", audit)
    authorization = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )
    loaded = await get_authorization_or_404(integration_db_session, authorization.id)

    # WHEN an admin revokes it
    revoked = await revoke_authorization(integration_db_session, loaded, other_user.id)

    # THEN it is revoked by that admin, journaled, and cannot be revoked again
    assert revoked.status is McpAuthorizationStatusEnum.revoked
    assert revoked.revoked_by_user_id == other_user.id
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["entity_type"] == "mcp_authorization"
    assert audit.await_args.kwargs["entity_id"] == authorization.id
    assert audit.await_args.kwargs["new_values"]["status"] == "revoked"
    with pytest.raises(McpAuthorizationAlreadyRevokedError):
        await revoke_authorization(integration_db_session, loaded, other_user.id)


@pytest.mark.asyncio
async def test_an_unknown_authorization_is_not_found(integration_db_session, owner):
    # GIVEN an id that matches no row
    # WHEN it is loaded
    # THEN 404
    with pytest.raises(McpAuthorizationNotFoundError):
        await get_authorization_or_404(integration_db_session, owner.id)


@pytest.mark.asyncio
async def test_the_usage_timestamp_is_throttled(integration_db_session, owner):
    # GIVEN an authorization used a moment ago
    authorization = await record_authorization(
        integration_db_session,
        user_id=owner.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture"],
    )
    await touch_last_used_at(integration_db_session, authorization)
    stored = await get_authorization(integration_db_session, owner.id, CLAUDE_CODE)
    first_use = stored.last_used_at
    assert first_use is not None

    # WHEN it is used again right away
    await touch_last_used_at(integration_db_session, stored)
    await integration_db_session.refresh(stored)

    # THEN the timestamp is not rewritten
    assert stored.last_used_at == first_use

    # WHEN the previous use is old enough
    stored.last_used_at = datetime.now(UTC) - timedelta(minutes=5)
    await integration_db_session.commit()
    await touch_last_used_at(integration_db_session, stored)
    await integration_db_session.refresh(stored)

    # THEN it is refreshed
    assert stored.last_used_at > first_use
