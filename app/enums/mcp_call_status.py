import enum


class McpCallStatusEnum(enum.StrEnum):
    """Outcome of one MCP tool call (``audit_mcp_call.status``).

    - success: the tool ran and answered
    - error: the tool was refused or failed (message in ``error_message``)
    - confirmation_requested: a write tool asked the user to confirm (mode
      ``confirm``); the tool itself did not run on that round
    """

    success = "success"
    error = "error"
    confirmation_requested = "confirmation_requested"
