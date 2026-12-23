"""FastMCP middlewares of the internal server: write mode and audit.

The toolbox app is called in-process by FastMCP, so the HTTP middlewares of
the main application (auth context, HTTP audit) never see a tool call. These
middlewares take over their job for the MCP channel.

- :class:`McpWriteModeMiddleware` applies ``MCP_WRITE_MODE`` to the tools
  tagged :data:`MCP_WRITE_TAG` (every non-GET route of the toolbox):
  ``disabled`` hides them from the client and refuses them; ``confirm`` asks
  the user to confirm each call through MCP elicitation before running it
  (guard pattern of protocol 2026-07-28: the first round returns the question,
  the client calls again with the answer); ``enabled`` runs them directly.
- :class:`McpAuditMiddleware` sets the audit ContextVars for the duration of
  the call, so the business audit rows (``audit_activity``) written by the
  services are attributed to the key owner, suffixed « (via MCP) », with
  ``source = mcp``; and writes one ``audit_mcp_call`` row per call (who,
  which tool, which arguments, outcome, duration), whatever the result.
"""

import json
import logging
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastmcp.exceptions import NotFoundError, ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import InputRequiredToolResult, ToolResult
from fastmcp.utilities.exceptions import get_http_status_code
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult

from app.core.context import (
    audit_source_ctx,
    request_id_ctx,
    user_id_ctx,
    user_name_ctx,
)
from app.enums.audit_source import AuditSourceEnum
from app.enums.mcp_call_status import McpCallStatusEnum
from app.enums.mcp_write_mode import McpWriteModeEnum
from app.exceptions.mcp_key import McpKeyInvalidError
from app.mcp.auth import MCP_SCOPE_WRITE, McpPrincipal, current_mcp_principal
from app.services.audit.mcp_call import log_mcp_call


logger = logging.getLogger(__name__)

# Tag of the tools that modify data (set by the component hook in server.py).
MCP_WRITE_TAG = "ecriture"
# First protocol version with the multi-round-trip elicitation (SEP-2322) the
# confirmation relies on; versions are ISO dates, so they compare as strings.
MIN_PROTOCOL_VERSION_FOR_CONFIRMATION = "2026-07-28"
# Key of the confirmation request / response in the elicitation round trip.
CONFIRMATION_KEY = "confirmation"
CONFIRMATION_FIELD = "confirmer"
# Appended to the user name in the business audit so that an action driven by
# a model is told apart from the same action done by hand in the front.
MCP_ACTOR_SUFFIX = " (via MCP)"


# ``user_name`` of audit_activity and audit_mcp_call is String(255): a longer
# label would make the activity journal drop its row.
_ACTOR_NAME_MAX_CHARS = 255


def _actor_name(principal: McpPrincipal | None) -> str | None:
    """Audit name of the user, with the way in: the OAuth client's name (``Hamza
    DIOUANE (via Claude Code)``), or the generic suffix for a personal key."""
    if principal is None:
        return None
    if principal.oauth_client_name:
        label = f"{principal.display_name} (via {principal.oauth_client_name})"
    else:
        label = principal.display_name + MCP_ACTOR_SUFFIX
    return label[:_ACTOR_NAME_MAX_CHARS]


_PREVIEW_MAX_CHARS = 1_500


def _protocol_version(context: MiddlewareContext) -> str | None:
    try:
        return context.fastmcp_context.request_context.protocol_version
    except AttributeError, ValueError:
        return None


def _token_may_write() -> bool:
    """Whether the token of the request carries the write scope.

    Every token carries the scopes of the server (a key gets them all, an
    OAuth client what it was granted); no token, no write.
    """
    token = get_access_token()
    return token is not None and MCP_SCOPE_WRITE in token.scopes


class McpWriteModeMiddleware(Middleware):
    def __init__(self, write_mode: McpWriteModeEnum, environment: str) -> None:
        self.write_mode = write_mode
        self.environment = environment

    async def on_list_tools(self, context: MiddlewareContext, call_next: CallNext):
        tools = await call_next(context)
        if self.write_mode is McpWriteModeEnum.disabled or not _token_may_write():
            return [tool for tool in tools if MCP_WRITE_TAG not in tool.tags]
        return tools

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        if not await self._is_write_tool(context):
            return await call_next(context)

        if self.write_mode is McpWriteModeEnum.disabled:
            raise ToolError(
                "Les outils d'écriture du serveur MCP sont désactivés sur cet "
                f"environnement ({self.environment}).",
                log_level=logging.WARNING,
            )
        if not _token_may_write():
            raise ToolError(
                "Cet assistant a été connecté sans le droit d'écriture (scope "
                "« ecriture ») : reconnectez-le à IPPER pour l'obtenir.",
                log_level=logging.WARNING,
            )
        if self.write_mode is McpWriteModeEnum.enabled:
            return await call_next(context)

        return await self._confirm_then_run(context, call_next)

    async def _is_write_tool(self, context: MiddlewareContext) -> bool:
        if context.fastmcp_context is None:
            return False
        try:
            tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
        except NotFoundError:
            # Let the call path answer "unknown tool".
            return False
        return MCP_WRITE_TAG in tool.tags

    async def _confirm_then_run(
        self, context: MiddlewareContext, call_next: CallNext
    ) -> ToolResult:
        """Mode ``confirm``: ask first, run on the round that carries an accept."""
        version = _protocol_version(context)
        if version is None or version < MIN_PROTOCOL_VERSION_FOR_CONFIRMATION:
            raise ToolError(
                "Cet environnement exige une confirmation du membre avant "
                "toute écriture, ce que ce client MCP ne gère pas (protocole "
                f"{version or 'inconnu'}). Mettez le client à jour (protocole MCP "
                f"{MIN_PROTOCOL_VERSION_FOR_CONFIRMATION} ou plus récent).",
                log_level=logging.WARNING,
            )

        # The second round must carry both the answer and the request state the
        # first round emitted: the SDK seals that state on the wire (tool name,
        # digest of the arguments, principal, TTL), so an accept forged without
        # a first round, or replayed with other arguments, is rejected.
        responses = context.fastmcp_context.input_responses
        if (
            responses is None
            or CONFIRMATION_KEY not in responses
            or context.fastmcp_context.request_state != CONFIRMATION_KEY
        ):
            return InputRequiredToolResult(self._confirmation_request(context))

        answer = responses[CONFIRMATION_KEY]
        confirmed = getattr(answer, "action", None) == "accept" and bool(
            (getattr(answer, "content", None) or {}).get(CONFIRMATION_FIELD)
        )
        if not confirmed:
            raise ToolError(
                "Action annulée : le membre n'a pas confirmé.",
                log_level=logging.WARNING,
            )
        return await call_next(context)

    def _confirmation_request(self, context: MiddlewareContext) -> InputRequiredResult:
        tool_name = context.message.name
        preview = json.dumps(
            context.message.arguments or {}, ensure_ascii=False, indent=2, default=str
        )
        if len(preview) > _PREVIEW_MAX_CHARS:
            preview = preview[:_PREVIEW_MAX_CHARS] + "\n…"
        params = ElicitRequestFormParams(
            message=(
                f"IPPER ({self.environment}) : confirmer l'exécution de « {tool_name} » "
                f"avec ces arguments ?\n\n{preview}"
            ),
            requested_schema={
                "type": "object",
                "properties": {
                    CONFIRMATION_FIELD: {
                        "type": "boolean",
                        "title": f"Exécuter {tool_name}",
                        "description": "Cocher pour appliquer la modification dans IPPER.",
                    }
                },
                "required": [CONFIRMATION_FIELD],
            },
        )
        return InputRequiredResult(
            input_requests={
                CONFIRMATION_KEY: ElicitRequest(
                    method="elicitation/create", params=params
                )
            },
            # Non-empty state = sealed by the SDK (``request_state_security`` of
            # the server) and required back on the second round.
            request_state=CONFIRMATION_KEY,
        )


class McpAuditMiddleware(Middleware):
    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        # Authentication already ran, so the principal is always there in
        # practice; should it be missing, the call is journaled without a user
        # rather than lost (the journal must never be the reason a call fails).
        principal: McpPrincipal | None
        try:
            principal = current_mcp_principal()
        except McpKeyInvalidError:
            principal = None

        request_id = uuid4()
        user_name = _actor_name(principal)
        tokens = (
            request_id_ctx.set(request_id),
            user_id_ctx.set(principal.user.id if principal else None),
            user_name_ctx.set(user_name),
            audit_source_ctx.set(AuditSourceEnum.mcp),
        )

        started = perf_counter()
        status = McpCallStatusEnum.success
        error_message: str | None = None
        try:
            result: Any = await call_next(context)
            if isinstance(result, InputRequiredToolResult):
                status = McpCallStatusEnum.confirmation_requested
            return result
        except Exception as exc:
            status = McpCallStatusEnum.error
            error_message = str(exc)
            http_status = get_http_status_code(exc)
            if http_status is not None and http_status < 500:
                logger.warning("MCP tool %s refused: %s", context.message.name, exc)
            else:
                logger.error("MCP tool %s failed", context.message.name, exc_info=exc)
            raise
        finally:
            duration_ms = int((perf_counter() - started) * 1000)
            await log_mcp_call(
                tool_name=context.message.name,
                arguments=context.message.arguments,
                status=status,
                duration_ms=duration_ms,
                user_id=principal.user.id if principal else None,
                user_name=user_name,
                mcp_key_id=principal.mcp_key_id if principal else None,
                oauth_client_id=principal.oauth_client_id if principal else None,
                request_id=request_id,
                protocol_version=_protocol_version(context),
                error_message=error_message,
            )
            request_id_ctx.reset(tokens[0])
            user_id_ctx.reset(tokens[1])
            user_name_ctx.reset(tokens[2])
            audit_source_ctx.reset(tokens[3])
