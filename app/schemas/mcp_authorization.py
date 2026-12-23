"""Schemas of the OAuth authorizations of the MCP clients (``/mcp-oauth/authorizations``).

An authorization is given on the consent page of the MCP OAuth server and
only listed and revoked here. ``scopes`` are what the client may attempt on
behalf of the account; the roles of the account apply on every call.
"""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.enums.mcp_authorization_status import McpAuthorizationStatusEnum
from app.schemas.base import APIModel


class McpAuthorizationListParams(APIModel):
    """Query parameters of the authorization listing."""

    all_users: bool = Field(
        default=False,
        description=(
            "Lister les autorisations de tous les utilisateurs "
            "(rôle ipper_admin requis)."
        ),
    )


class McpAuthorizationResponse(APIModel):
    id: UUID
    user_id: UUID
    user_email: str
    user_name: str | None = Field(
        default=None, description="Prénom et nom de l'utilisateur, s'ils sont connus."
    )
    client_id: str
    client_name: str | None = Field(
        default=None,
        description="Nom déclaré par le client MCP (« Claude Code », « Claude »...).",
    )
    scopes: list[str] = Field(
        description="Scopes accordés au client : lecture, ecriture."
    )
    status: McpAuthorizationStatusEnum
    last_authorized_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_by_user_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
