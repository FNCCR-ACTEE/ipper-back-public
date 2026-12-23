"""Confirmation round trip of the MCP write-mode middleware (``confirm`` mode)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastmcp.exceptions import ToolError
from fastmcp.tools.base import InputRequiredToolResult
import pytest

from app.enums.mcp_write_mode import McpWriteModeEnum
from app.mcp.middleware import (
    CONFIRMATION_FIELD,
    CONFIRMATION_KEY,
    MIN_PROTOCOL_VERSION_FOR_CONFIRMATION,
    McpWriteModeMiddleware,
)


def _context(
    input_responses: dict | None = None,
    request_state: str | None = None,
    protocol_version: str = MIN_PROTOCOL_VERSION_FOR_CONFIRMATION,
) -> SimpleNamespace:
    """A call context of a write tool, as the middleware reads it."""
    return SimpleNamespace(
        message=SimpleNamespace(name="creer_site", arguments={"nom": "Mairie"}),
        fastmcp_context=SimpleNamespace(
            input_responses=input_responses,
            request_state=request_state,
            request_context=SimpleNamespace(protocol_version=protocol_version),
        ),
    )


def _accepted() -> dict:
    return {
        CONFIRMATION_KEY: SimpleNamespace(
            action="accept", content={CONFIRMATION_FIELD: True}
        )
    }


@pytest.fixture
def middleware() -> McpWriteModeMiddleware:
    return McpWriteModeMiddleware(McpWriteModeEnum.confirm, "local")


@pytest.mark.asyncio
async def test_first_round_asks_for_confirmation_with_sealed_state(middleware):
    # GIVEN a write tool called for the first time (no answer yet)
    call_next = AsyncMock()

    # WHEN the middleware handles the call
    result = await middleware._confirm_then_run(_context(), call_next)

    # THEN the tool does not run and the client is asked to confirm, with a
    # request state the SDK seals and requires back on the next round
    call_next.assert_not_awaited()
    assert isinstance(result, InputRequiredToolResult)
    assert result.input_required.request_state == CONFIRMATION_KEY
    assert CONFIRMATION_KEY in result.input_required.input_requests


@pytest.mark.asyncio
async def test_accept_without_request_state_is_not_trusted(middleware):
    # GIVEN an accept answer sent directly, without the state of a first round
    call_next = AsyncMock()
    context = _context(input_responses=_accepted(), request_state=None)

    # WHEN the middleware handles the call
    result = await middleware._confirm_then_run(context, call_next)

    # THEN the write is not executed: the confirmation is asked again
    call_next.assert_not_awaited()
    assert isinstance(result, InputRequiredToolResult)


@pytest.mark.asyncio
async def test_accept_with_request_state_runs_the_tool(middleware):
    # GIVEN an accept answer carrying the state of the first round
    call_next = AsyncMock(return_value="done")
    context = _context(input_responses=_accepted(), request_state=CONFIRMATION_KEY)

    # WHEN the middleware handles the call
    result = await middleware._confirm_then_run(context, call_next)

    # THEN the tool runs
    call_next.assert_awaited_once_with(context)
    assert result == "done"


@pytest.mark.asyncio
async def test_declined_confirmation_cancels_the_tool(middleware):
    # GIVEN a declined (or unchecked) answer carrying the state of the first round
    call_next = AsyncMock()
    responses = {
        CONFIRMATION_KEY: SimpleNamespace(
            action="accept", content={CONFIRMATION_FIELD: False}
        )
    }
    context = _context(input_responses=responses, request_state=CONFIRMATION_KEY)

    # WHEN the middleware handles the call
    # THEN the action is cancelled and the tool does not run
    with pytest.raises(ToolError, match="annulée"):
        await middleware._confirm_then_run(context, call_next)
    call_next.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_protocol_client_is_refused(middleware):
    # GIVEN a client negotiating a protocol without the multi-round elicitation
    call_next = AsyncMock()
    context = _context(protocol_version="2025-11-25")

    # WHEN the middleware handles the call
    # THEN the write is refused with an explicit message
    with pytest.raises(ToolError, match="2026-07-28"):
        await middleware._confirm_then_run(context, call_next)
    call_next.assert_not_awaited()
