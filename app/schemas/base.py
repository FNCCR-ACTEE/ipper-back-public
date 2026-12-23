"""
Base schema for all Pydantic models in the API.
Schema de base pour tous les modèles Pydantic de l'API.

This module replaces fastapi-utils.APIModel using native Pydantic v2 features. It provides the same behaviors:
- Automatic snake_case → camelCase conversion for the API
- Support for ORM (SQLAlchemy) models
- Acceptance of both snake_case and camelCase formats in input
"""

from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from app.constants import SIREN_PATTERN
from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.validation import error_type
from app.utils.csv_injection import validate_no_formula


class APIModel(BaseModel):
    """
    Base class for all API schemas.

    Replaces fastapi_utils.api_model.APIModel with native Pydantic v2 features.

    Configuration :
    - alias_generator : Converts Python fields (snake_case) to camelCase for the API
    - populate_by_name : Accepts both snake_case and camelCase in input
    - from_attributes : Allows creation from ORM (SQLAlchemy) objects

    Example :
        ```python
        class UserResponse(APIModel):
            user_name: str  # Exposed as "userName" in the API
            email_address: str  # Exposed as "emailAddress" in the API
        ```
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


Siren9 = Annotated[str, StringConstraints(pattern=SIREN_PATTERN)]
"""SIREN string field: 9 digits, or a temporary "U" + 8 digits."""


SafeText = Annotated[str, BeforeValidator(validate_no_formula)]
"""Required string field that rejects values starting with a formula trigger.

Use on every user-controlled, free-text field that may end up in an XLSX or
CSV export. Pairs with ``app.utils.csv_injection.escape_excel_formula`` for
defense in depth at the output layer.
"""

SafeTextOptional = Annotated[str | None, BeforeValidator(validate_no_formula)]
"""Optional variant of :data:`SafeText`. ``None`` passes through untouched."""


NonBlankSafeText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
    AfterValidator(validate_no_formula),
]
"""Required free-text field: stripped, non-blank, and protected against CSV/Excel
formula injection. The formula check runs after stripping so a value like
``"  =SUM(A1)"`` cannot slip through the leading-character inspection."""


def none_forbidden(message: str) -> AfterValidator:
    """Reject an explicit ``None`` on an otherwise optional field.

    Pydantic only applies a field default when the key is *absent*: an explicit
    ``null`` reaches the validators, so the refusal is attached to the field
    (``loc`` in the 422 payload) instead of the whole body. Use it on patch
    schemas, where omitting the key means "unchanged" but ``null`` is a
    mistake: a ``NOT NULL`` column, or a value whose meaning is "both present
    or both absent".
    """
    code = error_type(ValidationErrorCodeEnum.none_forbidden)

    def _reject(value: Any) -> Any:
        if value is None:
            raise PydanticCustomError(code, message)
        return value

    return AfterValidator(_reject)


def default_to_zero(value: int | None) -> int:
    """Coerce a missing count to 0. Any other value passes through untouched."""
    return 0 if value is None else value


CountInt = Annotated[int, BeforeValidator(default_to_zero), Field(ge=0)]
"""Non-negative counter field that tolerates a ``None`` on input.

Use for schema fields backed by a ``NOT NULL`` integer column carrying a
``server_default``: the value only materialises once the row round-trips
through the database, so a detached ORM instance exposes no attribute at all.
Callers building a payload with ``getattr(obj, field, None)`` then pass an
explicit ``None``, which bypasses a plain ``Field(default=0)`` — Pydantic
only applies a default when the key is *absent*, not when it is ``None``.
"""


def round_to_two_decimals(value: float | None) -> float | None:
    """Round a float to 2 decimal places. ``None`` passes through untouched."""
    if value is None:
        return None
    return round(value, 2)


TwoDecimalsFloat = Annotated[float, AfterValidator(round_to_two_decimals)]
"""Required float field stored with at most 2 decimal places."""

TwoDecimalsFloatOptional = Annotated[
    float | None, AfterValidator(round_to_two_decimals)
]
"""Optional variant of :data:`TwoDecimalsFloat`. ``None`` passes through untouched."""
