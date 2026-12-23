"""Organisme public creation request error classes (IS-1786)."""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    DEMANDE_CREATION_OP_DEJA_EN_ATTENTE,
    DEMANDE_CREATION_OP_DEJA_TRAITEE,
    DEMANDE_CREATION_OP_NOM_REQUIS,
    DEMANDE_CREATION_OP_NON_TROUVEE,
    DEMANDE_CREATION_OP_SIREN_INDISPONIBLE,
)


class DemandeCreationOpNotFoundError(BaseError):
    """Raised when no creation request matches the given id."""

    def __init__(self, demande_id: UUID) -> None:
        super().__init__(
            name="DemandeCreationOpNotFoundError",
            message=DEMANDE_CREATION_OP_NON_TROUVEE.format(demande_id=demande_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class DemandeCreationOpDuplicateError(BaseError):
    """Raised when a pending creation request already exists for the SIREN."""

    def __init__(self, siren: str) -> None:
        super().__init__(
            name="DemandeCreationOpDuplicateError",
            message=DEMANDE_CREATION_OP_DEJA_EN_ATTENTE.format(siren=siren),
            status_code=HTTP_409_CONFLICT,
        )


class DemandeCreationOpAlreadyProcessedError(BaseError):
    """Raised when accepting/refusing a request that is no longer pending."""

    def __init__(self, demande_id: UUID, status: str) -> None:
        super().__init__(
            name="DemandeCreationOpAlreadyProcessedError",
            message=DEMANDE_CREATION_OP_DEJA_TRAITEE.format(
                demande_id=demande_id, status=status
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class DemandeCreationOpNomRequisError(BaseError):
    """Raised at acceptance when no name is available for the new OP."""

    def __init__(self) -> None:
        super().__init__(
            name="DemandeCreationOpNomRequisError",
            message=DEMANDE_CREATION_OP_NOM_REQUIS,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class DemandeCreationOpSirenIndisponibleError(BaseError):
    """Raised when the current user's ProConnect SIRET yields no usable SIREN (IS-1810)."""

    def __init__(self) -> None:
        super().__init__(
            name="DemandeCreationOpSirenIndisponibleError",
            message=DEMANDE_CREATION_OP_SIREN_INDISPONIBLE,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
