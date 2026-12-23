import enum


class AuditSourceEnum(enum.StrEnum):
    """Channel through which a business action reached IPPER (``audit_activity.source``).

    - ui: a logged-in user acting through the front (JWT)
    - mcp: a user acting through the internal MCP server (personal MCP key)
    - partner: a third party acting through the partner API (partner key)
    - system: a background job attributed to a system actor
    """

    ui = "ui"
    mcp = "mcp"
    partner = "partner"
    system = "system"
