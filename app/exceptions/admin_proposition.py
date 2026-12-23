"""Administrator proposition error classes."""

from starlette.status import HTTP_409_CONFLICT

from app.exceptions.base import BaseError
from app.ressources.string import PROPOSITION_ADMIN_OP_A_DEJA_UN_ADMINISTRATEUR


class AdminPropositionOpHasAdminError(BaseError):
    """Raised when an administrator is proposed for an OP that already has one (409)."""

    def __init__(self, op_id: str) -> None:
        super().__init__(
            name="AdminPropositionOpHasAdminError",
            message=PROPOSITION_ADMIN_OP_A_DEJA_UN_ADMINISTRATEUR.format(op_id=op_id),
            status_code=HTTP_409_CONFLICT,
        )
