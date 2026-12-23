"""Routes of the MCP toolbox: each one becomes an MCP tool.

They are thin layers over the existing services and schemas, so a tool gets
the same validations, permissions (``authorize()``) and audit as the
equivalent front action. The ``operation_id`` of a route is the tool name and
its ``summary``/``description`` are the tool description shown to the model:
write them for the model.
"""
