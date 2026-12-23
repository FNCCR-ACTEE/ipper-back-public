"""Custom exceptions for the authorization layer (permissions and resource access)."""

from starlette.status import HTTP_403_FORBIDDEN, HTTP_404_NOT_FOUND

from app.exceptions.base import BaseError
from app.ressources.string import RESSOURCE_INTROUVABLE


class InsufficientPermissionsError(BaseError):
    def __init__(self):
        super().__init__(
            name="InsufficientPermissionsError",
            message="Permissions insuffisantes pour effectuer cette action.",
            status_code=HTTP_403_FORBIDDEN,
        )


class ResourceAccessDeniedError(BaseError):
    """Raised when a user lacks permission on a resource. Returns 404 to hide existence."""

    def __init__(self):
        super().__init__(
            name="ResourceAccessDeniedError",
            message=RESSOURCE_INTROUVABLE,
            status_code=HTTP_404_NOT_FOUND,
        )


class OrganismeAccessDeniedError(BaseError):
    def __init__(self, op_id: int):
        super().__init__(
            name="OrganismeAccessDeniedError",
            message=f"Vous n'avez pas accès à l'organisme public {op_id}.",
            status_code=HTTP_403_FORBIDDEN,
        )
