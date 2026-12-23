"""Schemas of the personal MCP keys (``/mcp-keys``).

A key represents its owner on the MCP server: it carries no scope, the
owner's roles apply. The plaintext secret is returned once, at creation.
"""

from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.mcp_key_status import McpKeyStatusEnum
from app.schemas.base import APIModel, SafeText


class McpKeyCreate(APIModel):
    name: SafeText = Field(
        description="Libellé de la clé, pour la reconnaître (ex. « Claude Code — MacBook »)."
    )
    expires_at: datetime | None = Field(
        default=None,
        description="Date d'expiration (null = sans expiration).",
    )

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {"name": "Claude Code — MacBook", "expiresAt": "2027-01-01T00:00:00Z"}
            ]
        }
    )


class McpKeyListParams(APIModel):
    """Query parameters of the key listing."""

    all_users: bool = Field(
        default=False,
        description="Lister les clés de tous les utilisateurs (rôle ipper_admin requis).",
    )


class McpKeyResponse(APIModel):
    id: UUID
    user_id: UUID
    name: str
    key_prefix: str
    status: McpKeyStatusEnum
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_by_user_id: UUID | None = None
    last_used_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class McpKeyCreateResponse(McpKeyResponse):
    """Returned once at creation — the only place the plaintext key is exposed."""

    key: str = Field(
        description="La clé complète. Affichée une seule fois, jamais récupérable ensuite."
    )
