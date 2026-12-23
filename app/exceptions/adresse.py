"""Custom exceptions for the address (BAN) service."""

from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import BaseError, Loc
from app.exceptions.validation import field_error
from app.ressources.string import ADRESSE_NON_TROUVEE


class AdresseNotFoundError(BaseError):
    """Raised when a ``cle_interop_ban`` of a write payload is unknown, both
    locally and in the referentiel.

    This is a client input error on a request field, not a missing resource:
    the address is a value the caller sent, so it maps to a 422 like every
    other invalid value of a payload.
    """

    def __init__(self, cle_interop_ban: str, *, loc: Loc | None = None):
        message = ADRESSE_NON_TROUVEE.format(cle_interop_ban=cle_interop_ban)
        super().__init__(
            name="AdresseNotFoundError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=(
                None
                if loc is None
                else [
                    field_error(
                        ValidationErrorCodeEnum.adresse_not_found,
                        loc,
                        message,
                        cle_interop_ban,
                    )
                ]
            ),
        )
