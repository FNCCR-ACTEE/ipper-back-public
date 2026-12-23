"""Unit tests for public lighting consumption schemas."""

from pydantic import ValidationError
import pytest

from app.schemas.consommation_eclairage_public import (
    ConsommationEclairagePublicCreate,
    ConsommationEclairagePublicUpdate,
)


class TestConsommationEclairagePublicCreate:
    """Tests for ConsommationEclairagePublicCreate schema."""

    def test_create_with_valid_data(self):
        """Test creating with valid data."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }
        schema = ConsommationEclairagePublicCreate(**data)

        assert schema.op_id == "219400801"
        assert schema.annee == 2024
        assert schema.nombre_points_lumineux == 150
        assert schema.donnee_points_lumineux == 250.5

    def test_create_with_zero_values(self):
        """Test creating with zero values (valid)."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 0,
            "donneePointsLumineux": 0.0,
        }
        schema = ConsommationEclairagePublicCreate(**data)

        assert schema.nombre_points_lumineux == 0
        assert schema.donnee_points_lumineux == 0.0

    def test_create_with_negative_nombre_points_raises_error(self):
        """Test that negative nombrePointsLumineux raises validation error."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": -10,
            "donneePointsLumineux": 250.5,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicCreate(**data)

        assert "nombrePointsLumineux" in str(exc_info.value)

    def test_create_with_negative_donnee_points_raises_error(self):
        """Test that negative donneePointsLumineux raises validation error."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": -10.0,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicCreate(**data)

        assert "donneePointsLumineux" in str(exc_info.value)

    def test_create_with_year_before_2021_raises_error(self):
        """Test that year before 2021 raises validation error."""
        data = {
            "opId": "219400801",
            "annee": 2020,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicCreate(**data)

        assert "annee" in str(exc_info.value)

    def test_create_with_max_donnee_points(self):
        """Test creating with maximum donneePointsLumineux value."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 999999999.99,
        }
        schema = ConsommationEclairagePublicCreate(**data)

        assert schema.donnee_points_lumineux == 999999999.99

    def test_create_with_exceeding_donnee_points_raises_error(self):
        """Test that exceeding max donneePointsLumineux raises validation error."""
        data = {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 1000000000.00,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicCreate(**data)

        assert "donneePointsLumineux" in str(exc_info.value)

    def test_create_with_year_max_allowed(self):
        """Test creating with current year + 1 (max allowed)."""
        from datetime import datetime

        max_year = datetime.now().year + 1
        data = {
            "opId": "219400801",
            "annee": max_year,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }
        schema = ConsommationEclairagePublicCreate(**data)

        assert schema.annee == max_year

    def test_create_with_year_too_far_raises_error(self):
        """Test that year > current year + 1 raises validation error."""
        from datetime import datetime

        future_year = datetime.now().year + 2
        data = {
            "opId": "219400801",
            "annee": future_year,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicCreate(**data)

        assert "supérieure" in str(exc_info.value)


class TestConsommationEclairagePublicUpdate:
    """Tests for ConsommationEclairagePublicUpdate schema."""

    def test_update_with_nombre_points_only(self):
        """Test updating with only nombrePointsLumineux."""
        data = {
            "nombrePointsLumineux": 160,
        }
        schema = ConsommationEclairagePublicUpdate(**data)

        assert schema.nombre_points_lumineux == 160
        assert schema.donnee_points_lumineux is None

    def test_update_with_donnee_points_only(self):
        """Test updating with only donneePointsLumineux."""
        data = {
            "donneePointsLumineux": 275.25,
        }
        schema = ConsommationEclairagePublicUpdate(**data)

        assert schema.nombre_points_lumineux is None
        assert schema.donnee_points_lumineux == 275.25

    def test_update_with_both_fields(self):
        """Test updating with both fields."""
        data = {
            "nombrePointsLumineux": 170,
            "donneePointsLumineux": 280.5,
        }
        schema = ConsommationEclairagePublicUpdate(**data)

        assert schema.nombre_points_lumineux == 170
        assert schema.donnee_points_lumineux == 280.5

    def test_update_with_no_fields_raises_error(self):
        """Test that providing no fields raises validation error."""
        data = {}

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicUpdate(**data)

        assert "Au moins un champ" in str(exc_info.value)

    def test_update_with_negative_nombre_points_raises_error(self):
        """Test that negative nombrePointsLumineux raises validation error."""
        data = {
            "nombrePointsLumineux": -10,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicUpdate(**data)

        assert "nombrePointsLumineux" in str(exc_info.value)

    def test_update_with_negative_donnee_points_raises_error(self):
        """Test that negative donneePointsLumineux raises validation error."""
        data = {
            "donneePointsLumineux": -10.0,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicUpdate(**data)

        assert "donneePointsLumineux" in str(exc_info.value)

    def test_update_with_max_donnee_points(self):
        """Test updating with maximum donneePointsLumineux value."""
        data = {
            "donneePointsLumineux": 999999999.99,
        }
        schema = ConsommationEclairagePublicUpdate(**data)

        assert schema.donnee_points_lumineux == 999999999.99

    def test_update_with_exceeding_donnee_points_raises_error(self):
        """Test that exceeding max donneePointsLumineux raises validation error."""
        data = {
            "donneePointsLumineux": 1000000000.00,
        }

        with pytest.raises(ValidationError) as exc_info:
            ConsommationEclairagePublicUpdate(**data)

        assert "donneePointsLumineux" in str(exc_info.value)

    def test_update_with_zero_values(self):
        """Test updating with zero values (valid)."""
        data = {
            "nombrePointsLumineux": 0,
            "donneePointsLumineux": 0.0,
        }
        schema = ConsommationEclairagePublicUpdate(**data)

        assert schema.nombre_points_lumineux == 0
        assert schema.donnee_points_lumineux == 0.0
