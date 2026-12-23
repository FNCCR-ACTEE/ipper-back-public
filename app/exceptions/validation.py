"""Helpers of the field-level validation errors (HTTP 422).

Two layers build the same ``detail[]`` entry:

- a Pydantic validator raises ``pydantic_core.PydanticCustomError`` with
  :func:`error_type` as its type, so the error carries the ``loc`` of the field
  it validates;
- a service raises a :class:`app.exceptions.base.BaseError` subclass whose
  ``errors`` argument is built by :func:`field_error`, for the rules that need
  the persisted values (cross-field checks, SIREN lookup, referential lookup).

``value_error.<code>`` keeps every application code distinguishable from the
native Pydantic types (``enum``, ``missing``…), following the
``value_error.authorization`` precedent of ``app.services.authorization``.
"""

from collections.abc import Mapping
import math
from typing import Any

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import FieldError, Loc
from app.ressources.string import CSV_FORMULA_INJECTION_DETECTED


def error_type(code: ValidationErrorCodeEnum) -> str:
    """Return the ``detail[].type`` of an application validation code."""
    return f"value_error.{code}"


def json_safe(value: Any) -> Any:
    """Return ``value`` in a shape ``json.dumps`` serialises.

    The entry is rendered by ``JSONResponse``, whose ``json.dumps`` refuses a
    ``UUID``, a ``Decimal`` or a ``date``, and also refuses an infinite or NaN
    float (``allow_nan=False``): echoing such a leaf as a string keeps it from
    turning the error response into a 500. Finite numbers, booleans, strings
    and ``None`` pass through untouched, and lists and mappings are echoed
    element by element, so ``input`` reads like the value the client sent (a
    list of parcelle references stays a list).
    """
    if value is None or isinstance(value, str | bool | int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return str(value)
        return value
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [json_safe(item) for item in value]
    return str(value)


def field_error(
    code: ValidationErrorCodeEnum,
    loc: Loc,
    message: str,
    input_value: Any = None,
) -> FieldError:
    """Build one ``detail[]`` entry for the field at ``loc``.

    ``input_value`` is the rejected value, serialised under the ``input`` key of
    the entry (same key as a Pydantic error).
    """
    return FieldError(
        type=error_type(code),
        loc=loc,
        msg=message,
        input=json_safe(input_value),
    )


class CsvFormulaInjectionError(ValueError):
    """Raised when an input string would be parsed by Excel as a formula.

    Used by Pydantic field validators on user-controlled, exportable text
    fields. See :func:`app.utils.csv_injection.validate_no_formula`.
    """

    def __init__(self) -> None:
        super().__init__(CSV_FORMULA_INJECTION_DETECTED)
