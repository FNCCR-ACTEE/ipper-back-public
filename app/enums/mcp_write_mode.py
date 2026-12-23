import enum


class McpWriteModeEnum(enum.StrEnum):
    """How the internal MCP server exposes its write tools (``MCP_WRITE_MODE``).

    - disabled: write tools are not registered at all (the client never sees them)
    - confirm: write tools are exposed but each call must be confirmed by the user
      through MCP elicitation before it is applied
    - enabled: write tools run directly, without confirmation
    """

    disabled = "disabled"
    confirm = "confirm"
    enabled = "enabled"
