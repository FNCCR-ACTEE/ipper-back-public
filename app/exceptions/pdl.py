"""Custom exceptions for the PDL service."""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    PDL_ECLAIRAGE_SANS_REPARTITION,
    PDL_ENERGY_TYPE_MISMATCH,
    PDL_IDENTIFIANT_NE_CORRESPOND_PAS,
    PDL_IDENTIFIER_ALREADY_EXISTS,
    PDL_NOT_FOUND,
    PDL_RATTACHEMENT_ECLAIRAGE_NON_ELECTRICITE,
    PDL_RATTACHEMENT_INCHANGE,
    PDL_UNIT_NON_MODIFIABLE,
)


class PdlIdentifiantMismatchError(BaseError):
    """Raised by the MCP ``supprimer_pdl`` tool when the PDL identifier passed
    as a safeguard is not the one of the PDL being deleted."""

    def __init__(self, pdl_id: UUID, pdl_identifier: str, pdl_identifier_reel: str):
        super().__init__(
            name="PdlIdentifiantMismatchError",
            message=PDL_IDENTIFIANT_NE_CORRESPOND_PAS.format(
                pdl_identifier=pdl_identifier,
                pdl_id=pdl_id,
                pdl_identifier_reel=pdl_identifier_reel,
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class PDLNotFoundError(BaseError):
    def __init__(self, pdl_id: UUID):
        super().__init__(
            name="PDLNotFoundError",
            message=PDL_NOT_FOUND.format(pdl_id=pdl_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class PDLEnergyTypeMismatchError(BaseError):
    def __init__(self, type_energie: str, existing_type_energie: str):
        super().__init__(
            name="PDLEnergyTypeMismatchError",
            message=PDL_ENERGY_TYPE_MISMATCH.format(
                type_energie=type_energie, existing_type_energie=existing_type_energie
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class PDLUnitNonModifiableError(BaseError):
    """Raised when an update tries to change the unit of a PDL: the unit is
    fixed at creation, with or without consumptions."""

    def __init__(self, unit: str, existing_unit: str):
        super().__init__(
            name="PDLUnitNonModifiableError",
            message=PDL_UNIT_NON_MODIFIABLE.format(
                unit=unit, existing_unit=existing_unit
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class PDLIdentifierAlreadyExistsError(BaseError):
    def __init__(self, pdl_identifier: str, energy_class: str):
        super().__init__(
            name="PDLIdentifierAlreadyExistsError",
            message=PDL_IDENTIFIER_ALREADY_EXISTS.format(
                pdl_identifier=pdl_identifier, energy_class=energy_class
            ),
            status_code=HTTP_409_CONFLICT,
        )


class PDLNotOffNetworkError(BaseError):
    """Raised when trying to create a delivery for a non off-network PDL."""

    def __init__(self, pdl_id: UUID, energy_class: str):
        self.pdl_id = pdl_id
        self.energy_class = energy_class
        super().__init__(
            name="PDLNotOffNetworkError",
            message=(
                f"Le PDL {pdl_id} n'est pas de type hors réseau (type actuel: {energy_class}). "
                "Les livraisons ne sont autorisées que pour les PDL hors réseau."
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class PDLNotNetworkError(BaseError):
    """Raised when trying to create a consumption for an off-network PDL."""

    def __init__(self, pdl_id: UUID, energy_class: str):
        self.pdl_id = pdl_id
        self.energy_class = energy_class
        super().__init__(
            name="PDLNotNetworkError",
            message=(
                f"Le PDL {pdl_id} n'est pas de type réseau (type actuel: {energy_class}). "
                "Les consommations ne sont autorisées que pour les PDL réseau "
                "(électricité, gaz naturel, RCU/RFU)."
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class PDLRattachementInchangeError(BaseError):
    """Raised when a PDL is asked to switch to the attachment it already has."""

    def __init__(self, pdl_id: UUID, type_rattachement: str):
        super().__init__(
            name="PDLRattachementInchangeError",
            message=PDL_RATTACHEMENT_INCHANGE.format(
                pdl_id=pdl_id, type_rattachement=type_rattachement
            ),
            status_code=HTTP_409_CONFLICT,
        )


class PDLRattachementEclairageNonElectriciteError(BaseError):
    """Raised when a non-electricity PDL is asked to switch to public lighting."""

    def __init__(self, pdl_id: UUID, type_energie: str):
        super().__init__(
            name="PDLRattachementEclairageNonElectriciteError",
            message=PDL_RATTACHEMENT_ECLAIRAGE_NON_ELECTRICITE.format(
                pdl_id=pdl_id, type_energie=type_energie
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class PDLEclairageSansRepartitionError(BaseError):
    """Raised when a distribution is sent for a public lighting PDL."""

    def __init__(self, pdl_id: UUID):
        super().__init__(
            name="PDLEclairageSansRepartitionError",
            message=PDL_ECLAIRAGE_SANS_REPARTITION.format(pdl_id=pdl_id),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
