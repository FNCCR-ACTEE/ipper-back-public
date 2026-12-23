import enum


class McpKeyStatusEnum(enum.StrEnum):
    """Derived lifecycle status of a personal MCP key (never stored)."""

    active = "active"
    expired = "expired"
    revoked = "revoked"
