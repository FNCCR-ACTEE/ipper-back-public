"""Custom exceptions for the organisme public service."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    ORGANISME_PUBIC_NON_TROUVE,
    ORGANISME_PUBLIC_DEJA_EXISTANT,
    SIREN_NON_VALIDE,
)


class OrganismePublicNotFoundError(BaseError):
    def __init__(self, op_id: UUID):
        super().__init__(
            name="OrganismePublicNotFoundError",
            message=ORGANISME_PUBIC_NON_TROUVE.format(op_id=op_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class InvalidSirenError(BaseError):
    def __init__(self):
        super().__init__(
            name="InvalidSirenError",
            message=SIREN_NON_VALIDE,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class OrganismePublicAlreadyExistsError(BaseError):
    """Raised when an organisme public with the given SIREN already exists."""

    def __init__(self, siren: str):
        super().__init__(
            name="OrganismePublicAlreadyExistsError",
            message=ORGANISME_PUBLIC_DEJA_EXISTANT.format(siren=siren),
            status_code=HTTP_409_CONFLICT,
        )
