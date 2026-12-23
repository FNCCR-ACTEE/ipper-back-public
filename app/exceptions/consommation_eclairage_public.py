"""Custom exceptions for the public lighting consumption service."""

from uuid import UUID

from starlette.status import HTTP_404_NOT_FOUND

from app.exceptions.base import BaseError
from app.ressources.string import CONSOMMATION_ECLAIRAGE_PUBLIC_PAR_ID_NON_TROUVE


class ConsommationEclairagePublicNotFoundByIdError(BaseError):
    def __init__(self, consommation_eclairage_public_id: UUID):
        super().__init__(
            name="ConsommationEclairagePublicNotFoundByIdError",
            message=CONSOMMATION_ECLAIRAGE_PUBLIC_PAR_ID_NON_TROUVE.format(
                consommation_eclairage_public_id=consommation_eclairage_public_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )
