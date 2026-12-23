"""Internal MCP server (``/api/mcp``) reserved to the IPPER team.

The server lets an AI assistant (Claude Code, Claude Desktop) query and feed
IPPER *as the authenticated user*: a personal key resolves to a ``User`` and
every tool goes through the same services, permissions and audit as the front.
"""
