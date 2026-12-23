"""Unit tests for the SIREN-resolution vocabulary (app/enums/api_entreprise_statut.py)."""

import pytest

from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum


class TestApiEntrepriseStatutEnum:
    def test_values_are_the_resolution_cascade_vocabulary(self):
        """GIVEN the SIREN-resolution vocabulary WHEN listed THEN it is the
        exact set produced by resolve_siren_entity_type."""
        assert [member.value for member in ApiEntrepriseStatutEnum] == [
            "known_op",
            "public_op_external",
            "private_entity",
            "not_found",
        ]

    @pytest.mark.parametrize(
        "value", ["known_op", "public_op_external", "private_entity", "not_found"]
    )
    def test_canonical_values_round_trip(self, value):
        """GIVEN a canonical value WHEN building the member THEN name and
        value match, so str comparisons against DB columns keep working."""
        member = ApiEntrepriseStatutEnum(value)
        assert member.value == value
        assert member.name == value
        assert member == value  # str mixin: equal to the raw DB string

    @pytest.mark.parametrize("value", ["KNOWN_OP", "unknown", "", "public"])
    def test_only_the_canonical_spelling_is_accepted(self, value):
        """GIVEN a non-canonical spelling WHEN building the member THEN it is
        rejected — the column only ever holds the four cascade statuses."""
        with pytest.raises(ValueError):
            ApiEntrepriseStatutEnum(value)
