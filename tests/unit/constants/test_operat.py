"""Unit tests for the Operat coefficients and the usage mapping."""

from app.constants.operat import (
    CATEGORIE_OPERAT_PAR_USAGE,
    COEFFICIENTS_OPERAT,
    coefficients_for_usage,
)
from app.enums.categorie_operat import CategorieOperatEnum
from app.enums.usage_batiment import UsageBatimentEnum


class TestCategorieMapping:
    def test_every_usage_has_a_mapping_line(self):
        """GIVEN the IPPER building usages
        WHEN the mapping is read
        THEN every usage is listed, mapped or explicitly unmapped."""
        assert set(CATEGORIE_OPERAT_PAR_USAGE) == set(UsageBatimentEnum)

    def test_every_category_has_coefficients(self):
        """GIVEN the Operat categories
        WHEN the coefficients are read
        THEN each category has a heating and a cooling coefficient."""
        assert set(COEFFICIENTS_OPERAT) == set(CategorieOperatEnum)

    def test_retail_fire_stations_and_armed_forces_have_the_office_coefficients(
        self,
    ):
        """GIVEN the usages settled on the office category (retail and fire
        stations by the ADEME, armed forces by IPPER)
        WHEN their coefficients are resolved
        THEN they are the office ones of annexe II."""
        assert coefficients_for_usage("commerce") == (0.000247, 0.000198)
        assert coefficients_for_usage("secours_pompiers") == (0.000247, 0.000198)
        assert coefficients_for_usage("forces_armees") == (0.000247, 0.000198)

    def test_housing_has_the_highest_coefficients(self):
        """GIVEN the housing usage, settled by the ADEME on the highest
        coefficients, the ones of education
        WHEN its coefficients are resolved
        THEN they equal the education ones of annexe II."""
        assert coefficients_for_usage("logement_habitation") == (0.000314, 0.0000535)

    def test_usages_outside_the_tertiary_decree_have_no_coefficients(self):
        """GIVEN the usages the ADEME put outside the tertiary decree, and
        ``autres`` that the product team left without adjustment
        WHEN their coefficients are resolved
        THEN there are none."""
        for usage in (
            "batiments_usine",
            "alimentation_eau",
            "traitement_eaux_residuaires",
            "gestion_dechets",
            "cultuel",
            "autres",
        ):
            assert coefficients_for_usage(usage) is None, usage

    def test_school_is_education(self):
        """GIVEN the ECOLE usage
        WHEN its coefficients are resolved
        THEN they are the education ones of annexe II."""
        assert coefficients_for_usage("ecole") == (0.000314, 0.0000535)

    def test_unknown_or_unmapped_usage_has_no_coefficients(self):
        """GIVEN an unknown value, no value, or an usage mapped to no category
        WHEN the coefficients are resolved
        THEN there are none."""
        assert coefficients_for_usage("N_IMPORTE_QUOI") is None
        assert coefficients_for_usage(None) is None
        assert coefficients_for_usage(UsageBatimentEnum.cimetiere.value) is None
