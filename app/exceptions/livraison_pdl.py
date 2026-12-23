"""Custom exceptions for the PDL delivery (livraison) service."""

from uuid import UUID

from starlette.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND

from app.exceptions.base import BaseError


class LivraisonNotFoundError(BaseError):
    """Raised when a delivery is not found."""

    def __init__(self, livraison_id: UUID):
        self.livraison_id = livraison_id
        super().__init__(
            name="LivraisonNotFoundError",
            message=f"Livraison non trouvée avec l'ID: {livraison_id}",
            status_code=HTTP_404_NOT_FOUND,
        )


class InvalidUnitForEnergyTypeError(BaseError):
    """Raised when unit is not valid for the PDL's energy type."""

    def __init__(self, unit: str, energy_type: str, allowed_units: list[str]):
        self.unit = unit
        self.energy_type = energy_type
        self.allowed_units = allowed_units
        super().__init__(
            name="InvalidUnitForEnergyTypeError",
            message=(
                f"Unité '{unit}' non valide pour le type d'énergie '{energy_type}'. "
                f"Unités autorisées: {', '.join(allowed_units)}"
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )
