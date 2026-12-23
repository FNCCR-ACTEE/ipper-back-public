import enum


class McpAuthorizationStatusEnum(enum.StrEnum):
    """Derived lifecycle status of an OAuth authorization of an MCP client (never stored)."""

    active = "active"
    revoked = "revoked"
