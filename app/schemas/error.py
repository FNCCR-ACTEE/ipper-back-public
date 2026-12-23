"""Schemas of the error payloads documented in the OpenAPI of the routes.

They describe the two shapes the API answers on a validation error:

- the business envelope ``{message, name, status_code}`` of a
  :class:`app.exceptions.base.BaseError`, used by the rules that need the
  persisted values;
- the ``{detail: [...]}`` array of a Pydantic error.

Both carry, or add, the ``detail`` array of field-level errors when the error
is attached to a request field.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ValidationErrorItemSchema(BaseModel):
    """One field-level error, as FastAPI/Pydantic report it.

    Plain ``BaseModel``, not ``APIModel``: these keys travel exactly as the
    error handler writes them (``status_code``, ``loc``, ``msg``), with no
    camelCase aliasing.

    ``type``, ``loc``, ``msg`` and ``input`` are always present. The errors of
    Pydantic's built-in validators (an enumeration, a malformed integer, a
    bound) also carry ``url`` and, for a few types, ``ctx``; the
    ``value_error.*`` codes of this application carry neither.
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "type": "value_error.siren_not_found",
                    "loc": ["body", "batiments", 0, "sirenProprietaire"],
                    "msg": "Le SIREN 000000001 est introuvable dans la base et "
                    "auprès de l'API externe.",
                    "input": "000000001",
                }
            ]
        },
    )

    type: str = Field(
        ...,
        description=(
            "Code of the rule. The application codes are namespaced under "
            "`value_error.` (e.g. `value_error.siren_not_found`)."
        ),
    )
    loc: list[str | int] = Field(
        ...,
        description=(
            "Path of the offending value in the request body, JSON names and "
            "item indexes included, e.g. `['body', 'batiments', 1, 'nom']`."
        ),
    )
    msg: str = Field(..., description="Human message, in French")
    input: Any = Field(
        default=None, description="The rejected value, when it can be echoed"
    )
    url: str | None = Field(
        default=None,
        description=(
            "Documentation of the failing constraint (errors of Pydantic's "
            "built-in validators only, absent on a `value_error.*` code)"
        ),
    )
    ctx: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Values of the failing constraint, e.g. its bound (errors of "
            "Pydantic's built-in validators only, and not for every type)"
        ),
    )


class FieldValidationErrorResponse(BaseModel):
    """Body of a 422 validation error.

    ``message``, ``name`` and ``status_code`` are present when the error comes
    from a business rule; a Pydantic error only carries ``detail``. Plain
    ``BaseModel``: the keys are the ones the error handler writes, snake_case
    included.
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "message": "Le SIREN 000000001 est introuvable dans la base "
                    "et auprès de l'API externe.",
                    "name": "SirenNotFoundError",
                    "status_code": 422,
                    "detail": [
                        {
                            "type": "value_error.siren_not_found",
                            "loc": ["body", "sirenProprietaire"],
                            "msg": "Le SIREN 000000001 est introuvable dans la "
                            "base et auprès de l'API externe.",
                            "input": "000000001",
                        }
                    ],
                },
                {
                    "detail": [
                        {
                            "type": "value_error.none_forbidden",
                            "loc": ["body", "nom"],
                            "msg": "Le nom ne peut pas être null. Omettez le "
                            "champ pour ne pas le modifier.",
                            "input": None,
                        }
                    ]
                },
            ]
        },
    )

    message: str | None = Field(
        default=None,
        description="Message of a business error (absent on a schema error)",
    )
    name: str | None = Field(
        default=None,
        description="Stable identifier of a business error (absent on a schema error)",
    )
    status_code: int | None = Field(
        default=None, description="HTTP status of a business error"
    )
    detail: list[ValidationErrorItemSchema] = Field(
        ..., description="One entry per field-level error"
    )
