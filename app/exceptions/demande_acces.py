"""Custom exceptions for the access request (demande d'accès) service."""

from uuid import UUID

from starlette.status import HTTP_400_BAD_REQUEST, HTTP_404_NOT_FOUND, HTTP_409_CONFLICT

from app.exceptions.base import BaseError
from app.ressources.string import (
    DEMANDE_ACCES_DEJA_EN_ATTENTE,
    DEMANDE_ACCES_DEJA_TRAITEE,
    DEMANDE_ACCES_NON_TROUVEE,
    DEMANDE_ACCES_ROLE_EXISTANT,
)


class DemandeAccesNotFoundError(BaseError):
    """Raised when an access request is not found."""

    def __init__(self, demande_id: UUID):
        super().__init__(
            name="DemandeAccesNotFoundError",
            message=DEMANDE_ACCES_NON_TROUVEE.format(demande_id=demande_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class DemandeAccesDuplicateError(BaseError):
    """Raised when a pending access request already exists for the same user+OP."""

    def __init__(self, user_id: UUID, op_id: str):
        super().__init__(
            name="DemandeAccesDuplicateError",
            message=DEMANDE_ACCES_DEJA_EN_ATTENTE.format(user_id=user_id, op_id=op_id),
            status_code=HTTP_409_CONFLICT,
        )


class DemandeAccesAlreadyProcessedError(BaseError):
    """Raised when trying to process an already processed access request."""

    def __init__(self, demande_id: UUID, status: str):
        super().__init__(
            name="DemandeAccesAlreadyProcessedError",
            message=DEMANDE_ACCES_DEJA_TRAITEE.format(
                demande_id=demande_id, status=status
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class DemandeAccesUserAlreadyHasRoleError(BaseError):
    """Raised when the user already has a role on the target OP."""

    def __init__(self, user_id: UUID, op_id: str):
        super().__init__(
            name="DemandeAccesUserAlreadyHasRoleError",
            message=DEMANDE_ACCES_ROLE_EXISTANT.format(user_id=user_id, op_id=op_id),
            status_code=HTTP_409_CONFLICT,
        )
