"""Custom exceptions for the public lighting armoires (armoire d'éclairage)."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    ARMOIRE_DEJA_PRESENTE,
    ARMOIRE_NOT_FOUND,
    ARMOIRE_PDL_NON_ECLAIRAGE,
    ARMOIRE_VIDE,
)


class ArmoireEclairageNotFoundError(BaseError):
    def __init__(self, armoire_id: UUID):
        super().__init__(
            name="ArmoireEclairageNotFoundError",
            message=ARMOIRE_NOT_FOUND.format(armoire_id=armoire_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class ArmoirePdlNonEclairageError(BaseError):
    """Raised when an armoire is given to a PDL attached to sites and buildings."""

    def __init__(self, pdl_id: UUID):
        super().__init__(
            name="ArmoirePdlNonEclairageError",
            message=ARMOIRE_PDL_NON_ECLAIRAGE.format(pdl_id=pdl_id),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ArmoireDejaPresenteError(BaseError):
    """Raised when an armoire is created for a PDL that already has one."""

    def __init__(self, pdl_id: UUID, armoire_id: UUID):
        super().__init__(
            name="ArmoireDejaPresenteError",
            message=ARMOIRE_DEJA_PRESENTE.format(pdl_id=pdl_id, armoire_id=armoire_id),
            status_code=HTTP_409_CONFLICT,
        )


class ArmoireVideError(BaseError):
    """Raised when an update would leave an armoire with neither name nor address."""

    def __init__(self):
        super().__init__(
            name="ArmoireVideError",
            message=ARMOIRE_VIDE,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
