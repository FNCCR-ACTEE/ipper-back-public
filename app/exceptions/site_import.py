"""Custom exceptions for the site import service."""

from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.exceptions.base import BaseError


class SiteImportValidationError(BaseError):
    """Raised when the CSV file fails validation (missing columns, empty, etc.)."""

    def __init__(self, message: str):
        super().__init__(
            name="SiteImportValidationError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
