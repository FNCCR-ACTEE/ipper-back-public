"""Custom exceptions for the annual consumptions of a water meter."""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError, FieldError
from app.ressources.string import (
    CONSOMMATION_EAU_CONFLIT,
    CONSOMMATION_EAU_INVALIDE,
    CONSOMMATION_EAU_NON_TROUVEE,
    CONSOMMATION_EAU_PDL_NON_EAU,
)


class PDLNotEauError(BaseError):
    """Raised when a water volume is entered on a PDL that is not a water meter."""

    def __init__(self, pdl_id: UUID, energy_class: str):
        self.pdl_id = pdl_id
        self.energy_class = energy_class
        super().__init__(
            name="PDLNotEauError",
            message=CONSOMMATION_EAU_PDL_NON_EAU.format(
                pdl_id=pdl_id, energy_class=energy_class
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class ConsommationEauAnneesInvalidesError(BaseError):
    """Raised when at least one entry is refused: nothing is written.

    A water entry is all or nothing. Every refused line is reported with the
    path of the value at fault, so the client can point at each row.
    """

    def __init__(self, errors: list[FieldError]):
        self.nombre = len(errors)
        super().__init__(
            name="ConsommationEauAnneesInvalidesError",
            message=CONSOMMATION_EAU_INVALIDE.format(nombre=self.nombre),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=errors,
        )


class ConsommationEauNotFoundError(BaseError):
    """Raised when a yearly water volume is not found."""

    def __init__(self, consommation_eau_id: UUID):
        self.consommation_eau_id = consommation_eau_id
        super().__init__(
            name="ConsommationEauNotFoundError",
            message=CONSOMMATION_EAU_NON_TROUVEE.format(
                consommation_eau_id=consommation_eau_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )


class ConsommationEauYearsConflictError(BaseError):
    """Raised when a year was entered concurrently by another call."""

    def __init__(self):
        super().__init__(
            name="ConsommationEauYearsConflictError",
            message=CONSOMMATION_EAU_CONFLIT,
            status_code=HTTP_409_CONFLICT,
        )
