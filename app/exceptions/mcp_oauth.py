"""Error classes of the OAuth authentication of the MCP server.

All inherit from :class:`app.exceptions.base.BaseError` and render through the
shared handler in ``app/exceptions/handler.py``.
"""

from starlette.status import HTTP_403_FORBIDDEN

from app.exceptions.base import BaseError


class McpOAuthUnknownUserError(BaseError):
    """Raised when the ProConnect identity matches no IPPER account.

    The MCP connector only authenticates existing accounts: creating one goes
    through the first login on the IPPER application. ``redirect_code`` is the
    value of the ``mcp`` query parameter the login page of the front receives.
    """

    redirect_code = "compte-inconnu"

    def __init__(self, email: str):
        super().__init__(
            name="McpOAuthUnknownUserError",
            message=(
                f"Aucun compte IPPER pour {email} : connectez-vous d'abord sur "
                "l'application IPPER avant de connecter votre assistant."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )


class McpOAuthUserInactiveError(BaseError):
    """Raised when the IPPER account behind the OAuth token is inactive or pending."""

    redirect_code = "compte-inactif"

    def __init__(self):
        super().__init__(
            name="McpOAuthUserInactiveError",
            message="Compte IPPER inactif ou en attente d'activation.",
            status_code=HTTP_403_FORBIDDEN,
        )


class McpOAuthOrganismeExcluError(BaseError):
    """Raised when the organisation of the account is on the exclusion list."""

    redirect_code = "organisme-exclu"

    def __init__(self):
        super().__init__(
            name="McpOAuthOrganismeExcluError",
            message="Votre organisme n'a pas accès à IPPER.",
            status_code=HTTP_403_FORBIDDEN,
        )
