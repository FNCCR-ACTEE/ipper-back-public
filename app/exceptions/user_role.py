"""Custom exceptions for the user role service."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import USER_ROLE_NOT_FOUND_MESSAGE


class UserRoleNotFoundError(BaseError):
    def __init__(self, user_id, op_id):
        super().__init__(
            name="UserRoleNotFound",
            status_code=HTTP_404_NOT_FOUND,
            message=USER_ROLE_NOT_FOUND_MESSAGE.format(user_id=user_id, op_id=op_id),
        )


class UserRoleConflictError(BaseError):
    """Erreur levée lorsqu'un utilisateur possède déjà un rôle différent pour un OP."""

    def __init__(
        self, user_id: UUID, existing_role: str, requested_role: str, op_id: UUID
    ):
        self.user_id = user_id
        self.existing_role = existing_role
        self.requested_role = requested_role
        self.op_id = op_id
        super().__init__(
            name="UserRoleConflictError",
            message=(
                f"Le membre {user_id} possède déjà le rôle '{existing_role}' pour l'OP {op_id}. "
                f"Impossible de créer le rôle '{requested_role}'. "
                "Utilisez l'endpoint PATCH pour mettre à jour le rôle existant."
            ),
            status_code=HTTP_409_CONFLICT,
        )


class GlobalRoleWithOpIdError(BaseError):
    """Raised when a global role is assigned with an opId."""

    def __init__(self, role: str):
        super().__init__(
            name="GlobalRoleWithOpIdError",
            message=f"Le rôle global '{role}' ne doit pas avoir d'opId",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class OpRoleWithoutOpIdError(BaseError):
    """Raised when an OP-scoped role is assigned without an opId."""

    def __init__(self, role: str):
        super().__init__(
            name="OpRoleWithoutOpIdError",
            message=f"Le rôle '{role}' nécessite un opId",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
