"""Custom exceptions for the geometry utilities."""

from starlette.status import HTTP_400_BAD_REQUEST

from app.exceptions.base import BaseError
from app.ressources.string import UNSUPPORTED_WKB_TYPE_MESSAGE


class UnsupportedWKBTypeError(BaseError):
    def __init__(self, type_: str):
        super().__init__(
            name="UnsupportedWKBTypeError",
            message=UNSUPPORTED_WKB_TYPE_MESSAGE.format(type=type_),
            status_code=HTTP_400_BAD_REQUEST,
        )
