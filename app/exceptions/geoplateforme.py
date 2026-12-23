"""IGN Géoplateforme (geocoding) error classes."""

from starlette.status import HTTP_502_BAD_GATEWAY, HTTP_504_GATEWAY_TIMEOUT

from app.exceptions.base import BaseError


class GeoplateformeApiError(BaseError):
    """Raised when the geocoding API answers an error or an unreadable payload."""

    def __init__(self, detail: str):
        super().__init__(
            name="GeoplateformeApiError",
            message=f"Erreur de l'API de géocodage IGN : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
        )


class GeoplateformeTimeoutError(BaseError):
    """Raised when the geocoding API does not answer in time."""

    def __init__(self):
        super().__init__(
            name="GeoplateformeTimeoutError",
            message="L'API de géocodage IGN n'a pas répondu à temps.",
            status_code=HTTP_504_GATEWAY_TIMEOUT,
        )
