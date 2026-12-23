"""Partner API key error classes.

All inherit from :class:`app.exceptions.base.BaseError` and render through the
global handler in ``app/api.py``.
"""

from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_429_TOO_MANY_REQUESTS,
)

from app.exceptions.base import BaseError


class PartnerKeyInvalidError(BaseError):
    """Raised when the presented key is missing, malformed, or unknown."""

    def __init__(self):
        super().__init__(
            name="PartnerKeyInvalidError",
            message="Clé API manquante ou invalide.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class PartnerKeyExpiredError(BaseError):
    """Raised when the key's expiration date has passed."""

    def __init__(self):
        super().__init__(
            name="PartnerKeyExpiredError",
            message="Clé API expirée.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class PartnerKeyRevokedError(BaseError):
    """Raised when the key has been revoked by an admin."""

    def __init__(self):
        super().__init__(
            name="PartnerKeyRevokedError",
            message="Clé API révoquée.",
            status_code=HTTP_401_UNAUTHORIZED,
        )


class PartnerKeyRateLimitedError(BaseError):
    """Raised when the key exceeded its requests-per-minute limit.

    ``headers`` carries the ``Retry-After`` value (seconds until the next
    window); ``base_error_handler`` forwards it to the response.
    """

    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        self.headers = {"Retry-After": str(retry_after)}
        super().__init__(
            name="PartnerKeyRateLimitedError",
            message="Limite de requêtes par minute dépassée pour cette clé API.",
            status_code=HTTP_429_TOO_MANY_REQUESTS,
        )


class PartnerKeyScopeDeniedError(BaseError):
    """Raised when a key lacks the required scope or targets another OP."""

    def __init__(self):
        super().__init__(
            name="PartnerKeyScopeDeniedError",
            message="Cette clé API n'a pas la permission d'accéder à cette ressource.",
            status_code=HTTP_403_FORBIDDEN,
        )


class PartnerKeyInvalidScopeError(BaseError):
    """Raised at creation when a requested scope string is not recognised."""

    def __init__(self, scope: str):
        super().__init__(
            name="PartnerKeyInvalidScopeError",
            message=f"Scope invalide: '{scope}'.",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class PartnerKeyScopeRequiresGlobalError(BaseError):
    """Raised when a global-only scope is granted on a single OP."""

    def __init__(self, scope: str):
        super().__init__(
            name="PartnerKeyScopeRequiresGlobalError",
            message=(
                f"Le scope '{scope}' ne peut être accordé qu'au niveau global "
                '(entrée "global"), pas sur un organisme public.'
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class PartnerKeyNotFoundError(BaseError):
    """Raised when a partner API key is not found."""

    def __init__(self, partner_key_id):
        super().__init__(
            name="PartnerKeyNotFoundError",
            message=f"Clé partenaire introuvable: {partner_key_id}.",
            status_code=HTTP_404_NOT_FOUND,
        )


class PartnerKeyAlreadyRevokedError(BaseError):
    """Raised when revoking a key that is already revoked."""

    def __init__(self):
        super().__init__(
            name="PartnerKeyAlreadyRevokedError",
            message="Cette clé API est déjà révoquée.",
            status_code=HTTP_409_CONFLICT,
        )


class PartnerKeyCollectiviteScopeError(BaseError):
    """Raised when a collectivité key asks for a scope beyond the data reads."""

    def __init__(self, scope: str):
        super().__init__(
            name="PartnerKeyCollectiviteScopeError",
            message=(
                f"Le scope `{scope}` n'est pas disponible pour une clé de "
                "collectivité : seules les données en lecture le sont."
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class PartnerKeyLimitReachedError(BaseError):
    """Raised when an OP already holds the maximum number of active keys."""

    def __init__(self, limit: int):
        super().__init__(
            name="PartnerKeyLimitReachedError",
            message=(
                f"Votre collectivité a atteint {limit} clés actives, le maximum "
                "autorisé. Révoquez une clé dont vous n'avez plus besoin pour en "
                "créer une nouvelle."
            ),
            status_code=HTTP_409_CONFLICT,
        )
