"""Unit tests for the Operat degree-day and adjustment formulas."""

import pytest

from app.utils.dju import (
    ECART_MAX,
    ECART_MIN,
    degree_days,
    ecart_borne,
    facteur_ajustement,
    part_estimee,
)


class TestDegreeDays:
    def test_cold_day_is_heating_only(self):
        """GIVEN a day entirely below 18 °C (Lille winter, 2 / 10 °C)
        WHEN the degree-days are computed
        THEN heating is 18 − Tmoy and cooling is 0."""
        dj = degree_days(2.0, 10.0)
        assert dj.chauffage == pytest.approx(12.0)
        assert dj.refroidissement == 0.0

    def test_hot_day_is_cooling_only(self):
        """GIVEN a day entirely above 18 °C (heat wave, 22 / 34 °C)
        WHEN the degree-days are computed
        THEN cooling is Tmoy − 18 and heating is 0."""
        dj = degree_days(22.0, 34.0)
        assert dj.chauffage == 0.0
        assert dj.refroidissement == pytest.approx(10.0)

    def test_mid_season_day_splits_with_the_weighted_formula(self):
        """GIVEN 18 °C between Tmin and Tmax (14 / 24 °C)
        WHEN the degree-days are computed
        THEN both sides follow the 0,08 + 0,42 × share formula of annexe III."""
        dj = degree_days(14.0, 24.0)
        assert dj.chauffage == pytest.approx(4 * (0.08 + 0.42 * 0.4))
        assert dj.refroidissement == pytest.approx(6 * (0.08 + 0.42 * 0.6))

    def test_threshold_equal_to_tmin_is_cooling(self):
        """GIVEN Tmin exactly at the threshold
        WHEN the degree-days are computed
        THEN the day counts as a cooling day (S <= Tmin)."""
        dj = degree_days(18.0, 26.0)
        assert dj.chauffage == 0.0
        assert dj.refroidissement == pytest.approx(4.0)


class TestEcartBorne:
    def test_amberieu_2024_is_plus_seventeen_percent(self):
        """GIVEN the Ambérieu normal (2 605 DJch) and the 2024 actuals (2 223)
        WHEN the gap is computed
        THEN it is +17 %, inside the bounds."""
        assert ecart_borne(2605, 2223) == pytest.approx(0.1718, abs=1e-4)

    def test_gap_is_bounded_above(self):
        """GIVEN actuals far below the normal
        WHEN the gap is computed
        THEN it is capped at +100 %."""
        assert ecart_borne(1000, 100) == ECART_MAX

    def test_gap_is_bounded_below(self):
        """GIVEN actuals far above the normal
        WHEN the gap is computed
        THEN it is floored at −50 %."""
        assert ecart_borne(100, 1000) == ECART_MIN

    def test_no_actual_degree_day_means_no_gap(self):
        """GIVEN a period without any degree-day (tropical cooling-free month)
        WHEN the gap is computed
        THEN it is 0 instead of a division by zero."""
        assert ecart_borne(12.0, 0.0) == 0.0


class TestPartEstimee:
    def test_share_is_coefficient_times_normal(self):
        """GIVEN the school coefficient and a 2 500 DJ normal
        WHEN the share is estimated
        THEN it is 0,000314 × 2 500 = 78,5 %."""
        assert part_estimee(0.000314, 2500) == pytest.approx(0.785)

    def test_share_is_capped_at_one(self):
        """GIVEN a very cold station
        WHEN the share is estimated
        THEN it never exceeds 100 %."""
        assert part_estimee(0.000314, 5000) == 1.0


class TestFacteurAjustement:
    def test_full_site_heating_only(self):
        """GIVEN a 60 % heating share and a +17 % gap, no cooling
        WHEN the factor is computed
        THEN it is 1 + 0,6 × 0,17."""
        facteur = facteur_ajustement(
            part_chauffage=0.6,
            ecart_chauffage=0.17,
            part_refroidissement=0.0,
            ecart_refroidissement=0.5,
        )
        assert facteur == pytest.approx(1.102)

    def test_surface_shares_weight_each_term(self):
        """GIVEN half the floor area heated and a quarter cooled
        WHEN the factor is computed
        THEN each term is weighted by its surface share."""
        facteur = facteur_ajustement(
            part_chauffage=0.5,
            ecart_chauffage=0.2,
            part_refroidissement=0.1,
            ecart_refroidissement=-0.4,
            part_surface_chauffee=0.5,
            part_surface_refroidie=0.25,
        )
        assert facteur == pytest.approx(1 + 0.5 * 0.5 * 0.2 + 0.25 * 0.1 * -0.4)
