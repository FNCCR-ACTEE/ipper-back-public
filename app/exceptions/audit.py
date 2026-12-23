"""Audit domain error classes."""

from uuid import UUID

from starlette.status import HTTP_404_NOT_FOUND

from app.exceptions.base import BaseError


class AuditActivityNotFoundError(BaseError):
    """Raised when an audit activity log entry cannot be found by its ID."""

    def __init__(self, activity_id: UUID):
        self.activity_id = activity_id
        super().__init__(
            name="AuditActivityNotFoundError",
            message=f"Journal d'activité introuvable avec l'ID : {activity_id}",
            status_code=HTTP_404_NOT_FOUND,
        )
