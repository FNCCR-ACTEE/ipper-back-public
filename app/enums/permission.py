import enum


class PermissionEnum(enum.StrEnum):
    """Permission types for resource access control.

    - read: View/consult resources
    - write: Create/modify resources
    - delete: Remove resources
    """

    read = "read"
    write = "write"
    delete = "delete"
