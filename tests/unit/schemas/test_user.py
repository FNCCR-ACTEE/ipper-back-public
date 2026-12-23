"""Tests for user schemas (API Entreprise snapshot exposure)."""

from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError
import pytest

from app.constants.user import USER_PREFERENCES_MAX_KEYS
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.schemas.user import UserPreferencesUpdate, UserResponse


def _minimal_user_payload(**overrides) -> dict:
    """Minimal valid UserResponse payload, overridable per test."""
    payload = {
        "id": uuid4(),
        "email": "user@example.com",
    }
    payload.update(overrides)
    return payload


class TestUserResponseApiEntrepriseFields:
    """API Entreprise snapshot fields on UserResponse."""

    def test_fields_default_to_none(self):
        """
        GIVEN a UserResponse built without the API Entreprise snapshot
        WHEN instantiated
        THEN both fields default to None (snapshot never taken)
        """
        schema = UserResponse(**_minimal_user_payload())

        assert schema.api_entreprise_nom is None
        assert schema.api_entreprise_statut is None

    def test_model_validate_from_orm_like_user(self):
        """
        GIVEN an ORM-like user carrying the snapshot columns
        WHEN validated with from_attributes
        THEN the fields are picked up and the statut is coerced to the enum
        """
        user = SimpleNamespace(
            **_minimal_user_payload(
                api_entreprise_nom="BTP CONSULTANTS",
                api_entreprise_statut="private_entity",
            )
        )

        schema = UserResponse.model_validate(user, from_attributes=True)

        assert schema.api_entreprise_nom == "BTP CONSULTANTS"
        assert schema.api_entreprise_statut is ApiEntrepriseStatutEnum.private_entity

    def test_serializes_in_camel_case_with_raw_statut_value(self):
        """
        GIVEN a UserResponse with the snapshot populated
        WHEN dumped by alias in JSON mode
        THEN keys are camelCase and the statut is the raw string value
        """
        schema = UserResponse(
            **_minimal_user_payload(
                api_entreprise_nom="MINISTERE DE LA TRANSITION ECOLOGIQUE",
                api_entreprise_statut=ApiEntrepriseStatutEnum.public_op_external,
            )
        )

        dumped = schema.model_dump(by_alias=True, mode="json")

        assert dumped["apiEntrepriseNom"] == "MINISTERE DE LA TRANSITION ECOLOGIQUE"
        assert dumped["apiEntrepriseStatut"] == "public_op_external"

    def test_rejects_unknown_statut(self):
        """
        GIVEN a statut outside the resolution vocabulary
        WHEN building the schema
        THEN a ValidationError is raised (application is the source of truth)
        """
        with pytest.raises(ValidationError):
            UserResponse(
                **_minimal_user_payload(api_entreprise_statut="something_else")
            )


class TestUserResponsePreferences:
    """The front-owned preferences bag on UserResponse."""

    def test_preferences_default_to_empty_bag(self):
        """
        GIVEN a UserResponse built without preferences
        WHEN instantiated
        THEN preferences is an empty dict, never None
        """
        schema = UserResponse(**_minimal_user_payload())

        assert schema.preferences == {}

    def test_preferences_read_from_orm_like_user(self):
        """
        GIVEN an ORM-like user carrying a preferences bag
        WHEN validated from attributes
        THEN the bag is exposed as is
        """
        user = SimpleNamespace(
            **_minimal_user_payload(preferences={"tutoBienvenueVu": True})
        )

        schema = UserResponse.model_validate(user, from_attributes=True)

        assert schema.preferences == {"tutoBienvenueVu": True}


class TestUserPreferencesUpdate:
    """Input validation of PATCH /auth/me/preferences."""

    def test_accepts_camel_case_keys_with_boolean_values(self):
        """
        GIVEN lowerCamelCase keys mapped to real booleans
        WHEN building the patch
        THEN the bag is kept untouched
        """
        patch = UserPreferencesUpdate(
            preferences={"tutoBienvenueVu": True, "encartDataHidden": False}
        )

        assert patch.preferences == {"tutoBienvenueVu": True, "encartDataHidden": False}

    @pytest.mark.parametrize("key", ["tuto_rnb", "TutoRnb", "tuto-rnb", "", "1abc"])
    def test_rejects_keys_outside_lower_camel_case(self, key):
        """
        GIVEN a key that is not a lowerCamelCase identifier
        WHEN building the patch
        THEN a ValidationError is raised
        """
        with pytest.raises(ValidationError):
            UserPreferencesUpdate(preferences={key: True})

    @pytest.mark.parametrize("value", ["yes", "true", 1, 0, None])
    def test_rejects_non_boolean_values(self, value):
        """
        GIVEN a value that is not a real boolean (strict mode)
        WHEN building the patch
        THEN a ValidationError is raised
        """
        with pytest.raises(ValidationError):
            UserPreferencesUpdate(preferences={"tutoBienvenueVu": value})

    def test_rejects_more_keys_than_the_limit(self):
        """
        GIVEN one key more than USER_PREFERENCES_MAX_KEYS
        WHEN building the patch
        THEN a ValidationError is raised
        """
        too_many = {f"k{i}": True for i in range(USER_PREFERENCES_MAX_KEYS + 1)}

        with pytest.raises(ValidationError):
            UserPreferencesUpdate(preferences=too_many)

    def test_accepts_exactly_the_limit(self):
        """
        GIVEN exactly USER_PREFERENCES_MAX_KEYS keys
        WHEN building the patch
        THEN the patch is valid
        """
        at_limit = {f"k{i}": True for i in range(USER_PREFERENCES_MAX_KEYS)}

        assert len(UserPreferencesUpdate(preferences=at_limit).preferences) == (
            USER_PREFERENCES_MAX_KEYS
        )
