"""Unit tests for compute_site_niveau_hpe pure function.

Exhaustive coverage of all 16 possible subsets of HPE statuses + error cases.
"""

import pytest

from app.services.site import compute_site_niveau_hpe


class TestComputeSiteNiveauHpe:
    """Test the function that computes site niveau HPE from building statuses."""

    # --- 0 buildings (1 case) ---

    def test_empty_list_returns_none(self):
        """GIVEN no buildings WHEN computing site HPE THEN return None."""
        assert compute_site_niveau_hpe([]) is None

    # --- 1 status subsets — C(4,1) = 4 cases ---

    def test_single_non_renseigne(self):
        """GIVEN one building non_renseigne WHEN computing THEN non_renseigne."""
        assert compute_site_niveau_hpe(["non_renseigne"]) == "non_renseigne"

    def test_single_non_atteint(self):
        """GIVEN one building non_atteint WHEN computing THEN non_atteint."""
        assert compute_site_niveau_hpe(["non_atteint"]) == "non_atteint"

    def test_single_en_cours(self):
        """GIVEN one building en_cours WHEN computing THEN en_cours."""
        assert compute_site_niveau_hpe(["en_cours"]) == "en_cours"

    def test_single_atteint(self):
        """GIVEN one building atteint WHEN computing THEN atteint."""
        assert compute_site_niveau_hpe(["atteint"]) == "atteint"

    # --- 2 status subsets — C(4,2) = 6 cases ---

    def test_non_renseigne_and_non_atteint(self):
        """GIVEN non_renseigne + non_atteint WHEN computing THEN non_renseigne."""
        assert (
            compute_site_niveau_hpe(["non_renseigne", "non_atteint"]) == "non_renseigne"
        )

    def test_non_renseigne_and_en_cours(self):
        """GIVEN non_renseigne + en_cours WHEN computing THEN non_renseigne."""
        assert compute_site_niveau_hpe(["non_renseigne", "en_cours"]) == "non_renseigne"

    def test_non_renseigne_and_atteint(self):
        """GIVEN non_renseigne + atteint WHEN computing THEN non_renseigne."""
        assert compute_site_niveau_hpe(["non_renseigne", "atteint"]) == "non_renseigne"

    def test_non_atteint_and_en_cours(self):
        """GIVEN non_atteint + en_cours WHEN computing THEN non_atteint."""
        assert compute_site_niveau_hpe(["non_atteint", "en_cours"]) == "non_atteint"

    def test_non_atteint_and_atteint(self):
        """GIVEN non_atteint + atteint WHEN computing THEN non_atteint."""
        assert compute_site_niveau_hpe(["non_atteint", "atteint"]) == "non_atteint"

    def test_en_cours_and_atteint(self):
        """GIVEN en_cours + atteint WHEN computing THEN en_cours."""
        assert compute_site_niveau_hpe(["en_cours", "atteint"]) == "en_cours"

    # --- 3 status subsets — C(4,3) = 4 cases ---

    def test_non_renseigne_non_atteint_en_cours(self):
        """GIVEN 3 statuses including non_renseigne WHEN computing THEN non_renseigne."""
        assert (
            compute_site_niveau_hpe(["non_renseigne", "non_atteint", "en_cours"])
            == "non_renseigne"
        )

    def test_non_renseigne_non_atteint_atteint(self):
        """GIVEN 3 statuses including non_renseigne WHEN computing THEN non_renseigne."""
        assert (
            compute_site_niveau_hpe(["non_renseigne", "non_atteint", "atteint"])
            == "non_renseigne"
        )

    def test_non_renseigne_en_cours_atteint(self):
        """GIVEN 3 statuses including non_renseigne WHEN computing THEN non_renseigne."""
        assert (
            compute_site_niveau_hpe(["non_renseigne", "en_cours", "atteint"])
            == "non_renseigne"
        )

    def test_non_atteint_en_cours_atteint(self):
        """GIVEN non_atteint + en_cours + atteint WHEN computing THEN non_atteint."""
        assert (
            compute_site_niveau_hpe(["non_atteint", "en_cours", "atteint"])
            == "non_atteint"
        )

    # --- 4 status subset — C(4,4) = 1 case ---

    def test_all_four_statuses(self):
        """GIVEN all 4 statuses WHEN computing THEN non_renseigne (most blocking)."""
        assert (
            compute_site_niveau_hpe(
                ["non_renseigne", "non_atteint", "en_cours", "atteint"]
            )
            == "non_renseigne"
        )

    # --- Error cases ---

    def test_unknown_status_raises_value_error(self):
        """GIVEN unknown status WHEN computing THEN raise ValueError."""
        with pytest.raises(ValueError, match="Unknown HPE status"):
            compute_site_niveau_hpe(["atteint", "inconnu"])

    def test_empty_string_status_raises_value_error(self):
        """GIVEN empty string status WHEN computing THEN raise ValueError."""
        with pytest.raises(ValueError, match="Unknown HPE status"):
            compute_site_niveau_hpe([""])
