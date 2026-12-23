"""Unit tests for the shared schema annotations of ``app.schemas.base``."""

from typing import Annotated

from pydantic import Field, ValidationError
import pytest

from app.schemas.base import APIModel, CountInt, none_forbidden


class _CounterModel(APIModel):
    """Minimal holder exercising the CountInt annotation."""

    nb: CountInt = 0


class TestCountInt:
    """CountInt keeps a NOT NULL counter usable from detached ORM instances."""

    def test_explicit_none_becomes_zero(self):
        """GIVEN a payload carrying an explicit None
        WHEN the model is built
        THEN the counter falls back to 0 instead of raising
        """
        assert _CounterModel(nb=None).nb == 0

    def test_missing_key_uses_the_declared_default(self):
        """GIVEN a payload with no counter at all
        WHEN the model is built
        THEN the declared default applies
        """
        assert _CounterModel().nb == 0

    @pytest.mark.parametrize("value", [0, 1, 42])
    def test_actual_counts_pass_through(self, value):
        """GIVEN a real counter value
        WHEN the model is built
        THEN the value is preserved untouched
        """
        assert _CounterModel(nb=value).nb == value

    def test_non_numeric_values_are_still_rejected(self):
        """GIVEN a value that is neither None nor a number
        WHEN the model is built
        THEN validation still fails: the annotation only tolerates None
        """
        with pytest.raises(ValidationError):
            _CounterModel(nb="beaucoup")

    def test_negative_values_are_rejected(self):
        """GIVEN a negative value
        WHEN the model is built
        THEN validation fails: a counter is always non-negative
        """
        with pytest.raises(ValidationError):
            _CounterModel(nb=-1)


class _NoneForbiddenModel(APIModel):
    """Minimal holder exercising the none_forbidden annotation."""

    nom: Annotated[str | None, none_forbidden("Le nom ne peut pas être null.")] = None
    parcelles: Annotated[
        list[str] | None, none_forbidden("Les parcelles ne peuvent pas être null.")
    ] = Field(default=None, min_length=1)


class TestNoneForbidden:
    """An explicit null is refused on a field whose omission means "unchanged"."""

    def test_missing_key_keeps_the_default(self):
        """GIVEN a payload that omits the field
        WHEN the model is built
        THEN the default applies: omitting a field is not an error
        """
        assert _NoneForbiddenModel().nom is None

    def test_explicit_none_is_rejected_on_the_field(self):
        """GIVEN an explicit null
        WHEN the model is built
        THEN the error carries the location and the stable code of the field
        """
        with pytest.raises(ValidationError) as exc_info:
            _NoneForbiddenModel(nom=None)

        error = exc_info.value.errors()[0]
        assert error["type"] == "value_error.none_forbidden"
        assert error["loc"] == ("nom",)
        assert error["msg"] == "Le nom ne peut pas être null."

    def test_explicit_none_is_rejected_on_a_list_field(self):
        """GIVEN an explicit null on a list field
        WHEN the model is built
        THEN it is refused before the length constraint is looked at
        """
        with pytest.raises(ValidationError) as exc_info:
            _NoneForbiddenModel(parcelles=None)

        error = exc_info.value.errors()[0]
        assert error["type"] == "value_error.none_forbidden"
        assert error["loc"] == ("parcelles",)

    def test_values_still_reach_the_field_constraints(self):
        """GIVEN an empty list
        WHEN the model is built
        THEN the declared min_length still applies
        """
        with pytest.raises(ValidationError) as exc_info:
            _NoneForbiddenModel(parcelles=[])

        assert exc_info.value.errors()[0]["type"] == "too_short"
