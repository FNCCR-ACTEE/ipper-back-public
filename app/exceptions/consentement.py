"""Consent management error classes."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.enums.consentement_provider import ConsentementProviderEnum
from app.exceptions.base import BaseError
from app.ressources.string import (
    CONSENTEMENT_COLLECTE_DEJA_ACTIF,
    CONSENTEMENT_COLLECTE_DEJA_EXPIRE,
    CONSENTEMENT_COLLECTE_DEJA_REVOQUE,
    CONSENTEMENT_COLLECTE_DEMANDEUR_INTROUVABLE,
    CONSENTEMENT_COLLECTE_NON_TROUVE,
    CONSENTEMENT_COLLECTE_PREUVE_INTROUVABLE,
    CONSENTEMENT_COLLECTE_TITULAIRE_REQUIS,
)


class ConsentementCollecteAlreadyActiveError(BaseError):
    """Raised when an active consent already exists for the given (OP, provider)."""

    def __init__(self, op_id: str, provider: ConsentementProviderEnum):
        super().__init__(
            name="ConsentementCollecteAlreadyActiveError",
            message=CONSENTEMENT_COLLECTE_DEJA_ACTIF.format(
                op_id=op_id, provider=provider.value
            ),
            status_code=HTTP_409_CONFLICT,
        )


class ConsentementCollecteNotFoundError(BaseError):
    """Raised when a consent cannot be found by id."""

    def __init__(self, consentement_id: UUID):
        super().__init__(
            name="ConsentementCollecteNotFoundError",
            message=CONSENTEMENT_COLLECTE_NON_TROUVE.format(
                consentement_id=consentement_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )


class ConsentementCollecteAlreadyRevokedError(BaseError):
    """Raised when trying to revoke a consent that is already revoked."""

    def __init__(self, consentement_id: UUID):
        super().__init__(
            name="ConsentementCollecteAlreadyRevokedError",
            message=CONSENTEMENT_COLLECTE_DEJA_REVOQUE.format(
                consentement_id=consentement_id
            ),
            status_code=HTTP_409_CONFLICT,
        )


class ConsentementCollecteExpiredError(BaseError):
    """Raised when trying to revoke a consent that has already expired."""

    def __init__(self, consentement_id: UUID):
        super().__init__(
            name="ConsentementCollecteExpiredError",
            message=CONSENTEMENT_COLLECTE_DEJA_EXPIRE.format(
                consentement_id=consentement_id
            ),
            status_code=HTTP_409_CONFLICT,
        )


class ConsentementRevokeRequesterNotFoundError(BaseError):
    """Raised when revoke_requested_by_id does not match an existing user
    of the consent's OP.

    Also covers the "user exists but belongs to another OP" case on purpose:
    a single 422 prevents user-id enumeration by OP admins.
    """

    def __init__(self, user_id: UUID):
        super().__init__(
            name="ConsentementRevokeRequesterNotFoundError",
            message=CONSENTEMENT_COLLECTE_DEMANDEUR_INTROUVABLE.format(user_id=user_id),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ConsentementTitulaireRequiredError(BaseError):
    """Raised when a consent requiring a contract holder block (GRDF) is
    granted without it. The provider is a query param, so this cannot be a
    schema validator."""

    def __init__(self, provider: ConsentementProviderEnum):
        super().__init__(
            name="ConsentementTitulaireRequiredError",
            message=CONSENTEMENT_COLLECTE_TITULAIRE_REQUIS.format(
                provider=provider.label
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ConsentementPreuveNotFoundError(BaseError):
    """Raised when a proof document is asked for a consent that has no frozen
    proof: a provider without one (Enedis), or a GRDF consent granted before
    the proof was recorded."""

    def __init__(self, consentement_id: UUID):
        super().__init__(
            name="ConsentementPreuveNotFoundError",
            message=CONSENTEMENT_COLLECTE_PREUVE_INTROUVABLE.format(
                consentement_id=consentement_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )


class ConsentementPreuveGenerationError(Exception):
    """Raised when the proof document cannot be produced from a frozen proof
    (unknown text version, PDF engine failure, file over the GRDF limit).

    Not a ``BaseError`` on purpose: nothing the caller sent can fix it, so it
    surfaces as a server error."""
