"""Custom exceptions for the database layer."""

from starlette.status import HTTP_500_INTERNAL_SERVER_ERROR

from app.exceptions.base import BaseError
from app.ressources.string import SESSION_FACTORY_NOT_INITIALIZED


class SessionFactoryNotInitializedError(BaseError):
    def __init__(self):
        super().__init__(
            name="SessionFactoryNotInitializedError",
            message=SESSION_FACTORY_NOT_INITIALIZED,
            status_code=HTTP_500_INTERNAL_SERVER_ERROR,
        )
