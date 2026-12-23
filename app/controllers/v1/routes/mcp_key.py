"""Personal MCP key management endpoints (JWT-authenticated).

Lifecycle of the keys that identify a user on the internal MCP server:
create (secret shown once), list, revoke. Mounted under ``/mcp-keys``.

Authorization is delegated to ``app/services/mcp_key.py``: a global IPPER role
is required to create a key (the server is reserved to the internal team);
one manages one's own keys, ``ipper_admin`` manages every key.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.exceptions.mcp_key import McpKeyAdminRequiredError
from app.schemas.mcp_key import (
    McpKeyCreate,
    McpKeyCreateResponse,
    McpKeyListParams,
    McpKeyResponse,
)
from app.schemas.user import UserResponse
from app.services import mcp_key as mcp_key_service


router = APIRouter(
    prefix="/mcp-keys",
    dependencies=[Depends(current_user_dependency)],
)


@router.post(
    "",
    response_model=McpKeyCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a personal MCP key",
    description=(
        "Create a key identifying the current user on the internal MCP server. "
        "Reserved to accounts holding a global IPPER role. The full secret key "
        "is returned **once** and is never retrievable again."
    ),
)
async def create_mcp_key(
    payload: McpKeyCreate,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> McpKeyCreateResponse:
    mcp_key_service.assert_can_create_key(current_user)
    return await mcp_key_service.create_mcp_key(
        db=db, user_id=current_user.id, data=payload
    )


@router.get(
    "",
    response_model=list[McpKeyResponse],
    summary="List personal MCP keys",
    description=(
        "List the current user's keys (metadata only — no secret). "
        "`allUsers=true` lists every user's keys (ipper_admin only)."
    ),
)
async def list_mcp_keys(
    params: Annotated[McpKeyListParams, Query()],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> list[McpKeyResponse]:
    if params.all_users:
        if not mcp_key_service.is_mcp_admin(current_user):
            raise McpKeyAdminRequiredError()
        return await mcp_key_service.list_mcp_keys(db=db, user_id=None)
    return await mcp_key_service.list_mcp_keys(db=db, user_id=current_user.id)


@router.post(
    "/{mcp_key_id}/revoke",
    response_model=McpKeyResponse,
    summary="Revoke a personal MCP key",
    description=(
        "Revoke a key: subsequent MCP calls with it are refused. One revokes "
        "one's own keys; ipper_admin may revoke any key."
    ),
)
async def revoke_mcp_key(
    mcp_key_id: UUID,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> McpKeyResponse:
    key = await mcp_key_service.get_mcp_key_or_404(db, mcp_key_id)
    mcp_key_service.assert_can_manage_key(current_user, key)
    return await mcp_key_service.revoke_mcp_key(
        db=db, key=key, revoked_by_user_id=current_user.id
    )
