"""OAuth authorizations of the MCP clients (JWT-authenticated).

An authorization is given by the user on the consent page of the MCP OAuth
server when connecting an assistant; here it is listed and revoked. Mounted
under ``/mcp-oauth/authorizations``.

Authorization is delegated to ``app/services/mcp_authorization.py``: one
manages one's own authorizations, ``ipper_admin`` manages every one.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.exceptions.mcp_authorization import McpAuthorizationAdminRequiredError
from app.schemas.mcp_authorization import (
    McpAuthorizationListParams,
    McpAuthorizationResponse,
)
from app.schemas.user import UserResponse
from app.services import mcp_authorization as mcp_authorization_service
from app.services.mcp_key import is_mcp_admin


router = APIRouter(
    prefix="/mcp-oauth/authorizations",
    dependencies=[Depends(current_user_dependency)],
)


@router.get(
    "",
    response_model=list[McpAuthorizationResponse],
    summary="List the OAuth authorizations of the MCP clients",
    description=(
        "List the assistants the current user authorized to act on their behalf "
        "through the MCP server. `allUsers=true` lists every user's "
        "authorizations (ipper_admin only)."
    ),
)
async def list_mcp_authorizations(
    params: Annotated[McpAuthorizationListParams, Query()],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> list[McpAuthorizationResponse]:
    if params.all_users:
        if not is_mcp_admin(current_user):
            raise McpAuthorizationAdminRequiredError()
        return await mcp_authorization_service.list_authorizations(db=db, user_id=None)
    return await mcp_authorization_service.list_authorizations(
        db=db, user_id=current_user.id
    )


@router.post(
    "/{authorization_id}/revoke",
    response_model=McpAuthorizationResponse,
    summary="Revoke an OAuth authorization of an MCP client",
    description=(
        "Revoke an authorization: the tokens the assistant holds are refused on "
        "its next call and can no longer be refreshed. One revokes one's own "
        "authorizations; ipper_admin may revoke any."
    ),
)
async def revoke_mcp_authorization(
    authorization_id: UUID,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> McpAuthorizationResponse:
    authorization = await mcp_authorization_service.get_authorization_or_404(
        db, authorization_id
    )
    mcp_authorization_service.assert_can_manage_authorization(
        current_user, authorization
    )
    return await mcp_authorization_service.revoke_authorization(
        db=db, authorization=authorization, revoked_by_user_id=current_user.id
    )
