"""Persistence of the MCP tool call journal (``audit_mcp_call``).

Written by the MCP middleware for every tool call, whatever the outcome.
Like the activity audit, it runs in its own session and never raises: an
audit failure must not turn into a tool failure.
"""

import json
import logging
from typing import Any
from uuid import UUID

from app.db.database import db
from app.enums.mcp_call_status import McpCallStatusEnum
from app.models.audit.mcp_call import AuditMcpCall


logger = logging.getLogger(__name__)

# Arguments larger than this (serialised) are replaced by a marker, like the
# request bodies of audit_http_log.
_MAX_ARGUMENTS_BYTES = 10_000
_MAX_ERROR_MESSAGE_CHARS = 2_000
# Column sizes of audit_mcp_call: a journal row must never fail on a long value.
_MAX_TOOL_NAME_CHARS = 100
_MAX_USER_NAME_CHARS = 255


def _serialisable_arguments(arguments: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a JSON-safe, size-capped copy of the tool arguments."""
    if not arguments:
        return None
    serialised = json.dumps(arguments, default=str, ensure_ascii=False)
    if len(serialised.encode()) > _MAX_ARGUMENTS_BYTES:
        return {"_truncated": True, "size": len(serialised)}
    return json.loads(serialised)


async def log_mcp_call(
    *,
    tool_name: str,
    arguments: dict[str, Any] | None,
    status: McpCallStatusEnum,
    duration_ms: int,
    user_id: UUID | None,
    user_name: str | None,
    mcp_key_id: UUID | None,
    oauth_client_id: str | None,
    request_id: UUID | None,
    protocol_version: str | None,
    error_message: str | None = None,
) -> None:
    try:
        async with db.session_factory() as session:
            session.add(
                AuditMcpCall(
                    user_id=user_id,
                    user_name=user_name[:_MAX_USER_NAME_CHARS] if user_name else None,
                    mcp_key_id=mcp_key_id,
                    oauth_client_id=oauth_client_id,
                    tool_name=tool_name[:_MAX_TOOL_NAME_CHARS],
                    arguments=_serialisable_arguments(arguments),
                    status=status,
                    error_message=(
                        error_message[:_MAX_ERROR_MESSAGE_CHARS]
                        if error_message
                        else None
                    ),
                    duration_ms=duration_ms,
                    protocol_version=protocol_version,
                    request_id=request_id,
                )
            )
            await session.commit()
    except Exception:
        # Never fail a tool call because of its journal; surface the problem.
        logger.exception("Failed to log MCP call %s", tool_name)
