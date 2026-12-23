"""Error classes of the OAuth authorizations of the MCP clients.

All inherit from :class:`app.exceptions.base.BaseError` and render through the
shared handler in ``app/exceptions/handler.py``.
"""

from uuid import UUID

from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
)

from app.exceptions.base import BaseError


class McpAuthorizationRevokedError(BaseError):
    """Raised when a token belongs to an authorization that was revoked."""

    def __init__(self):
        super().__init__(
            name="McpAuthorizationRevokedError",
            message=(
                "L'autorisation de cet assistant a été révoquée : "
                "reconnectez-le à IPPER."
            ),
            status_code=HTTP_401_UNAUTHORIZED,
        )


class McpAuthorizationNotFoundError(BaseError):
    """Raised when the requested authorization does not exist."""

    def __init__(self, authorization_id: UUID):
        super().__init__(
            name="McpAuthorizationNotFoundError",
            message=f"Autorisation MCP introuvable: {authorization_id}.",
            status_code=HTTP_404_NOT_FOUND,
        )


class McpAuthorizationAlreadyRevokedError(BaseError):
    """Raised when revoking an authorization that is already revoked."""

    def __init__(self):
        super().__init__(
            name="McpAuthorizationAlreadyRevokedError",
            message="Cette autorisation MCP est déjà révoquée.",
            status_code=HTTP_409_CONFLICT,
        )


class McpAuthorizationAdminRequiredError(BaseError):
    """Raised when acting on another user's authorizations without ``ipper_admin``."""

    def __init__(self):
        super().__init__(
            name="McpAuthorizationAdminRequiredError",
            message=(
                "Seul un administrateur IPPER (ipper_admin) peut consulter ou "
                "révoquer les autorisations MCP des autres utilisateurs."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )
