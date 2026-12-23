"""Unit tests of the field-located validation errors (IS-1912 / IS-2073).

``app.exceptions.validation`` builds the ``detail[]`` entry of an error raised
from the service layer, and the validation codes are a contract: a client maps
them to its own messages, so a member may be added but never renamed.
"""

from datetime import date
from decimal import Decimal
import enum
import json
import uuid

import pytest

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.adresse import AdresseNotFoundError
from app.exceptions.base import BaseError
from app.exceptions.batiment import (
    BatimentNotOnSiteError,
    DuplicateBatimentIdError,
    SurfaceChauffeeValidationError,
    SurfacePlancherValidationError,
    SurfaceRefroidieValidationError,
)
from app.exceptions.referentiel import SirenNotFoundError
from app.exceptions.validation import error_type, field_error


class TestValidationErrorCodeEnum:
    def test_codes_are_a_stable_contract(self):
        """GIVEN the validation codes
        WHEN they are read
        THEN the list is exactly the published one: a client maps them to its
             own messages, so a member is never renamed nor removed
        """
        assert {code.value for code in ValidationErrorCodeEnum} == {
            "adresse_not_found",
            "annee_deja_saisie",
            "annee_en_double",
            "annee_future",
            "batiment_not_on_site",
            "duplicate_batiment_id",
            "emprise_rnbs_mismatch",
            "multiple_adresse_types",
            "none_forbidden",
            "parcelle_not_found",
            "siren_format",
            "siren_not_found",
            "surface_chauffee_gt_surface_plancher",
            "surface_plancher_lt_surface_chauffee",
            "surface_plancher_lt_surface_refroidie",
            "surface_refroidie_gt_surface_plancher",
        }

    def test_members_follow_the_enum_convention(self):
        """GIVEN the validation codes
        WHEN they are read
        THEN every member is snake_case with an identical value and a StrEnum base
        """
        assert issubclass(ValidationErrorCodeEnum, enum.StrEnum)
        for code in ValidationErrorCodeEnum:
            assert code.name == code.value
            assert code.name == code.name.lower()


class TestFieldError:
    def test_error_type_is_namespaced(self):
        """GIVEN a validation code
        WHEN its wire type is built
        THEN it is namespaced under value_error, like the Pydantic ones
        """
        assert (
            error_type(ValidationErrorCodeEnum.siren_not_found)
            == "value_error.siren_not_found"
        )

    def test_field_error_is_the_pydantic_shape(self):
        """GIVEN a code, a location and a message
        WHEN the detail entry is built
        THEN it carries type, loc, msg and input
        """
        assert field_error(
            ValidationErrorCodeEnum.siren_not_found,
            ("body", "sirenOccupant"),
            "introuvable",
            "999999998",
        ) == {
            "type": "value_error.siren_not_found",
            "loc": ("body", "sirenOccupant"),
            "msg": "introuvable",
            "input": "999999998",
        }

    @pytest.mark.parametrize(
        ("rejected", "echoed"),
        [
            pytest.param(None, None, id="none"),
            pytest.param(True, True, id="bool"),
            pytest.param(12, 12, id="int"),
            pytest.param(12.5, 12.5, id="float"),
            pytest.param("219400801", "219400801", id="str"),
            pytest.param(
                uuid.UUID("7c9e6679-7425-40de-944b-e07fc1f90ae7"),
                "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                id="uuid",
            ),
            pytest.param(Decimal("12.30"), "12.30", id="decimal"),
            pytest.param(date(2026, 12, 1), "2026-12-01", id="date"),
            pytest.param(float("inf"), "inf", id="inf"),
            pytest.param(float("-inf"), "-inf", id="-inf"),
            pytest.param(float("nan"), "nan", id="nan"),
            pytest.param(
                ["PARCELLE_INCONNUE"], ["PARCELLE_INCONNUE"], id="list-of-str"
            ),
            pytest.param(
                [uuid.UUID("7c9e6679-7425-40de-944b-e07fc1f90ae7")],
                ["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
                id="list-of-uuid",
            ),
            pytest.param({"cle": Decimal("12.30")}, {"cle": "12.30"}, id="mapping"),
        ],
    )
    def test_input_is_echoed_as_a_json_native_value(self, rejected, echoed):
        """GIVEN a rejected value of any type
        WHEN the detail entry is built
        THEN input is a value ``json.dumps`` serialises under the settings of
             ``JSONResponse`` (``allow_nan=False``), which refuses a UUID, a
             Decimal and a non-finite float; collections stay collections
        """
        entry = field_error(
            ValidationErrorCodeEnum.siren_not_found,
            ("body", "sirenOccupant"),
            "introuvable",
            rejected,
        )

        assert entry["input"] == echoed
        assert json.loads(json.dumps(entry, allow_nan=False))["input"] == echoed


class TestLocatedExceptions:
    """Service exceptions keep their envelope and add the located detail."""

    def test_siren_not_found(self):
        error = SirenNotFoundError("999999998", loc=("body", "sirenProprietaire"))

        assert error.status_code == 422
        assert error.errors == [
            {
                "type": "value_error.siren_not_found",
                "loc": ("body", "sirenProprietaire"),
                "msg": error.message,
                "input": "999999998",
            }
        ]

    def test_siren_not_found_without_location_has_no_detail(self):
        assert SirenNotFoundError("999999998").errors is None

    def test_adresse_not_found_is_a_payload_error(self):
        error = AdresseNotFoundError(
            "1111_1111_1111", loc=("body", "adressePrincipale")
        )

        assert error.status_code == 422
        assert error.errors[0]["type"] == "value_error.adresse_not_found"
        assert error.errors[0]["loc"] == ("body", "adressePrincipale")

    def test_batiment_not_on_site_carries_the_item_index(self):
        error = BatimentNotOnSiteError(
            "7c9e6679-7425-40de-944b-e07fc1f90ae7",
            "0b9c1c1e-0000-4000-8000-000000000000",
            loc=("body", "batiments", 1, "id"),
        )

        assert error.errors[0]["type"] == "value_error.batiment_not_on_site"
        assert error.errors[0]["loc"] == ("body", "batiments", 1, "id")

    def test_duplicate_batiment_id_carries_the_item_index(self):
        error = DuplicateBatimentIdError(
            "7c9e6679-7425-40de-944b-e07fc1f90ae7",
            loc=("body", "batiments", 1, "id"),
        )

        assert error.errors[0]["type"] == "value_error.duplicate_batiment_id"
        assert error.errors[0]["loc"] == ("body", "batiments", 1, "id")

    @pytest.mark.parametrize(
        ("error", "code", "loc", "message"),
        [
            (
                SurfaceChauffeeValidationError(
                    loc=("body", "surfaceChauffee"), value=500.0
                ),
                "value_error.surface_chauffee_gt_surface_plancher",
                ("body", "surfaceChauffee"),
                "Ne peut pas être supérieure à la surface plancher. "
                "Vérifiez votre saisie",
            ),
            (
                SurfaceRefroidieValidationError(
                    loc=("body", "surfaceRefroidie"), value=500.0
                ),
                "value_error.surface_refroidie_gt_surface_plancher",
                ("body", "surfaceRefroidie"),
                "Ne peut pas être supérieure à la surface plancher. "
                "Vérifiez votre saisie",
            ),
            (
                SurfacePlancherValidationError(
                    champ="surface_chauffee",
                    loc=("body", "surfacePlancher"),
                    value=50.0,
                ),
                "value_error.surface_plancher_lt_surface_chauffee",
                ("body", "surfacePlancher"),
                "Ne peut pas être inférieure à la surface chauffée. "
                "Vérifiez votre saisie",
            ),
            (
                SurfacePlancherValidationError(
                    champ="surface_refroidie",
                    loc=("body", "surfacePlancher"),
                    value=50.0,
                ),
                "value_error.surface_plancher_lt_surface_refroidie",
                ("body", "surfacePlancher"),
                "Ne peut pas être inférieure à la surface refroidie. "
                "Vérifiez votre saisie",
            ),
        ],
    )
    def test_surface_errors_name_the_field_to_correct(self, error, code, loc, message):
        """GIVEN a surface rule violation
        WHEN the exception is built
        THEN its message is the user-facing wording and its entry names the field
        """
        assert isinstance(error, BaseError)
        assert error.status_code == 422
        assert error.message == message
        assert error.errors[0]["type"] == code
        assert error.errors[0]["loc"] == loc
