"""Custom exceptions for the vehicle consumption service."""

from uuid import UUID

from starlette.status import HTTP_404_NOT_FOUND

from app.exceptions.base import BaseError
from app.ressources.string import CONSOMMATION_VEHICULE_PAR_ID_NON_TROUVE


class ConsommationVehiculeNotFoundByIdError(BaseError):
    def __init__(self, consommation_vehicule_id: UUID):
        super().__init__(
            name="ConsommationVehiculeNotFoundByIdError",
            message=CONSOMMATION_VEHICULE_PAR_ID_NON_TROUVE.format(
                consommation_vehicule_id=consommation_vehicule_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )
