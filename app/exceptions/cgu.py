"""CGU (terms of service) acceptance error classes."""

from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.exceptions.base import BaseError
from app.ressources.string import CGU_NON_ACCEPTEES


class CguNotAcceptedError(BaseError):
    """Raised when a user tries to activate their account without accepting the CGU."""

    def __init__(self) -> None:
        super().__init__(
            name="CguNotAcceptedError",
            message=CGU_NON_ACCEPTEES,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
