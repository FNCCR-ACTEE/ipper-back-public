"""Root of the business exception hierarchy.

Every domain exception of ``app.exceptions`` inherits from :class:`BaseError`
and carries the HTTP status code it maps to.
:func:`app.exceptions.handler.base_error_handler` renders any ``BaseError`` as
the API's standard error payload (``{"message", "name", "status_code"}``) for
the main, partner and MCP applications, plus a ``detail`` array of field-level
errors when the exception carries them.

This module must stay free of any ``app`` import so that every domain module
can depend on it without creating import cycles.
"""

from typing import Any, TypedDict


Loc = tuple[str | int, ...]
"""Path of a value inside the request body, JSON field names included.

``("body", "sirenProprietaire")`` or ``("body", "batiments", 0, "rnbs")``: the
same shape FastAPI/Pydantic give to ``detail[].loc``.
"""


class FieldError(TypedDict):
    """One field-level error detail, in the FastAPI/Pydantic 422 shape.

    ``loc`` is held as a tuple and serialised as a JSON array, exactly like the
    ``loc`` of a Pydantic error.
    """

    type: str
    loc: Loc
    msg: str
    input: Any


class BaseError(Exception):
    def __init__(
        self,
        name: str,
        message: str,
        status_code: int,
        *,
        errors: list[FieldError] | None = None,
    ):
        self.name = name
        self.message = message
        self.status_code = status_code
        self.errors = errors
        super().__init__(message)

    def __str__(self):
        return f"[{self.name}] {self.message} (HTTP {self.status_code})"

    def __repr__(self):
        return f"{self.__class__.__name__}(name={self.name!r}, message={self.message!r}, status_code={self.status_code})"
