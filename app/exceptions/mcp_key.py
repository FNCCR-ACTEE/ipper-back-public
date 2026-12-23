"""Personal MCP key and MCP access error classes.

All inherit from :class:`app.exceptions.base.BaseError` and render through the
shared handler in ``app/exceptions/handler.py``.
"""

from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
)

from app.exceptions.base import BaseError


class McpKeyInvalidError(BaseError):
    """Raised when the presented key is missing, malformed, or unknown."""

    def __init__(self):
        super().__init__(
            name="McpKeyInvalidError",
            message="Clé MCP manquante ou invalide.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class McpKeyExpiredError(BaseError):
    """Raised when the key's expiration date has passed."""

    def __init__(self):
        super().__init__(
            name="McpKeyExpiredError",
            message="Clé MCP expirée.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class McpKeyRevokedError(BaseError):
    """Raised when the key has been revoked."""

    def __init__(self):
        super().__init__(
            name="McpKeyRevokedError",
            message="Clé MCP révoquée.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class McpKeyUserInactiveError(BaseError):
    """Raised when the key belongs to a deactivated or still pending account."""

    def __init__(self):
        super().__init__(
            name="McpKeyUserInactiveError",
            message="Le compte associé à cette clé MCP est inactif ou en attente de validation.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class McpAccessDeniedError(BaseError):
    """Raised when the account holds no global IPPER role (internal team only)."""

    def __init__(self):
        super().__init__(
            name="McpAccessDeniedError",
            message=(
                "Le serveur MCP est réservé aux comptes internes IPPER "
                "(rôle global ipper_admin ou ipper_editor)."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )


class McpKeyNotFoundError(BaseError):
    """Raised when a personal MCP key is not found."""

    def __init__(self, mcp_key_id):
        super().__init__(
            name="McpKeyNotFoundError",
            message=f"Clé MCP introuvable: {mcp_key_id}.",
            status_code=HTTP_404_NOT_FOUND,
        )


class McpKeyAlreadyRevokedError(BaseError):
    """Raised when revoking a key that is already revoked."""

    def __init__(self):
        super().__init__(
            name="McpKeyAlreadyRevokedError",
            message="Cette clé MCP est déjà révoquée.",
            status_code=HTTP_409_CONFLICT,
        )


class McpKeyAdminRequiredError(BaseError):
    """Raised when acting on another user's key without the ipper_admin role."""

    def __init__(self):
        super().__init__(
            name="McpKeyAdminRequiredError",
            message=(
                "Lister ou révoquer les clés MCP des autres membres "
                "requiert le rôle ipper_admin."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )
