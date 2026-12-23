"""Integration tests of ``/mcp-oauth/authorizations`` (list, revoke)."""

from uuid import uuid4

import pytest
from starlette.status import (
    HTTP_200_OK,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
)

from app.services.mcp_authorization import record_authorization


CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
AUTHORIZATIONS_URL = "/api/v1/mcp-oauth/authorizations"


@pytest.mark.asyncio
async def test_a_user_lists_and_revokes_their_own_authorization(
    authenticated_async_client, user_token, integration_db_session
):
    # GIVEN a user who authorized Claude Code
    user = user_token["user"]
    authorization = await record_authorization(
        integration_db_session,
        user_id=user.id,
        client_id=CLAUDE_CODE,
        client_name="Claude Code",
        scopes=["lecture", "ecriture"],
    )

    # WHEN they list their authorizations
    response = await authenticated_async_client.get(AUTHORIZATIONS_URL)

    # THEN they see the row, camel-cased, with their identity and the scopes
    assert response.status_code == HTTP_200_OK
    [item] = response.json()
    assert item["id"] == str(authorization.id)
    assert item["clientName"] == "Claude Code"
    assert item["scopes"] == ["lecture", "ecriture"]
    assert item["status"] == "active"
    assert item["userEmail"] == user.email

    # WHEN they revoke it
    response = await authenticated_async_client.post(
        f"{AUTHORIZATIONS_URL}/{authorization.id}/revoke"
    )

    # THEN it is revoked by them, and a second revocation is a conflict
    assert response.status_code == HTTP_200_OK
    assert response.json()["status"] == "revoked"
    assert response.json()["revokedByUserId"] == str(user.id)
    response = await authenticated_async_client.post(
        f"{AUTHORIZATIONS_URL}/{authorization.id}/revoke"
    )
    assert response.status_code == HTTP_409_CONFLICT


@pytest.mark.asyncio
async def test_listing_every_user_requires_the_admin_role(authenticated_async_client):
    # GIVEN a user without the ipper_admin role
    # WHEN they ask for every user's authorizations
    response = await authenticated_async_client.get(
        AUTHORIZATIONS_URL, params={"allUsers": "true"}
    )

    # THEN they are refused
    assert response.status_code == HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_revoking_an_unknown_authorization_is_not_found(
    authenticated_async_client,
):
    # GIVEN an id that matches no authorization
    # WHEN it is revoked
    response = await authenticated_async_client.post(
        f"{AUTHORIZATIONS_URL}/{uuid4()}/revoke"
    )

    # THEN 404
    assert response.status_code == HTTP_404_NOT_FOUND
