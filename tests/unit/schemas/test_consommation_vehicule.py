"""Unit tests for vehicle consumption Pydantic schemas.

Tests validation logic for the simplified wide table architecture:
- Single schema with all 4 energies (essence, diesel, gaz, electric)
- Only 2 units: litre and kwh
"""

from datetime import datetime

from pydantic import ValidationError
import pytest

from app.enums.unite_consommation import UniteConsommationEnum
from app.schemas.consommation_vehicule import (
    ConsommationVehiculeByEnergieCreate,
    ConsommationVehiculeCreate,
    ConsommationVehiculeSaisie,
    ConsommationVehiculeUpdate,
)


# Test SIREN for all schema tests
TEST_OP_ID = "219400801"


class TestConsommationVehiculeByEnergieCreate:
    """Tests for ConsommationVehiculeByEnergieCreate schema (nested energy data)."""

    def test_valid_energy_with_defaults(self):
        """Test valid energy with default values (valeur=0, unit=litre, nombre_vehicules=0)."""
        # GIVEN: No data provided
        energy = ConsommationVehiculeByEnergieCreate()

        # THEN: Defaults are applied
        assert energy.valeur == 0
        assert energy.unit == UniteConsommationEnum.litre
        assert energy.nombre_vehicules == 0

    def test_valid_energy_litre(self):
        """Test valid energy with litre unit."""
        # GIVEN: Energy data with litre
        energy = ConsommationVehiculeByEnergieCreate(
            valeur=1500.0,
            unit=UniteConsommationEnum.litre,
            nombre_vehicules=12,
        )

        # THEN: All fields are correctly set
        assert energy.valeur == 1500.0
        assert energy.unit == UniteConsommationEnum.litre
        assert energy.nombre_vehicules == 12

    def test_valid_energy_kwh(self):
        """Test valid energy with kwh unit."""
        # GIVEN: Energy data with kwh
        energy = ConsommationVehiculeByEnergieCreate(
            valeur=5000.0,
            unit=UniteConsommationEnum.kwh,
            nombre_vehicules=3,
        )

        # THEN: All fields are correctly set
        assert energy.valeur == 5000.0
        assert energy.unit == UniteConsommationEnum.kwh
        assert energy.nombre_vehicules == 3

    def test_valid_energy_zero_values(self):
        """Test that zero values are accepted (means 'no consumption')."""
        # GIVEN: Zero consumption
        energy = ConsommationVehiculeByEnergieCreate(
            valeur=0,
            unit=UniteConsommationEnum.litre,
            nombre_vehicules=0,
        )

        # THEN: Zero values are valid
        assert energy.valeur == 0
        assert energy.nombre_vehicules == 0

    def test_invalid_negative_valeur(self):
        """Test that negative valeur is rejected."""
        # WHEN: Creating energy with negative valeur
        # THEN a ValidationError is raised
        with pytest.raises(ValidationError) as exc_info:
            ConsommationVehiculeByEnergieCreate(
                valeur=-1000.0,
                unit=UniteConsommationEnum.litre,
                nombre_vehicules=10,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_invalid_negative_nombre_vehicules(self):
        """Test that negative nombre_vehicules is rejected."""
        # WHEN: Creating energy with negative vehicles
        # THEN a ValidationError is raised
        with pytest.raises(ValidationError) as exc_info:
            ConsommationVehiculeByEnergieCreate(
                valeur=1000.0,
                unit=UniteConsommationEnum.litre,
                nombre_vehicules=-5,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)


class TestConsommationVehiculeCreate:
    """Tests for ConsommationVehiculeCreate schema (POST endpoint)."""

    def test_valid_create_all_energies(self):
        """Test valid creation with all 4 energies."""
        # GIVEN: Data for all 4 energies
        conso = ConsommationVehiculeCreate(
            op_id=TEST_OP_ID,
            annee=2024,
            essence=ConsommationVehiculeByEnergieCreate(
                valeur=1000.0, unit=UniteConsommationEnum.litre, nombre_vehicules=10
            ),
            diesel=ConsommationVehiculeByEnergieCreate(
                valeur=1500.0, unit=UniteConsommationEnum.litre, nombre_vehicules=12
            ),
            gaz=ConsommationVehiculeByEnergieCreate(
                valeur=500.0, unit=UniteConsommationEnum.litre, nombre_vehicules=5
            ),
            electrique=ConsommationVehiculeByEnergieCreate(
                valeur=5000.0, unit=UniteConsommationEnum.kwh, nombre_vehicules=3
            ),
        )

        # THEN: All fields are correctly set
        assert conso.op_id == TEST_OP_ID
        assert conso.annee == 2024
        assert conso.essence.valeur == 1000.0
        assert conso.diesel.valeur == 1500.0
        assert conso.gaz.valeur == 500.0
        assert conso.electrique.valeur == 5000.0
        assert conso.electrique.unit == UniteConsommationEnum.kwh

    def test_valid_create_with_defaults(self):
        """Test valid creation with default values (all energies = 0)."""
        # GIVEN: Only op_id and annee (all energies default to 0)
        conso = ConsommationVehiculeCreate(
            op_id=TEST_OP_ID,
            annee=2024,
        )

        # THEN: All energies are initialized with defaults (valeur=0)
        assert conso.essence.valeur == 0
        assert conso.diesel.valeur == 0
        assert conso.gaz.valeur == 0
        assert conso.electrique.valeur == 0
        assert conso.electrique.unit == UniteConsommationEnum.kwh  # Special default

    def test_valid_create_partial_energies(self):
        """Test valid creation with only some energies provided."""
        # GIVEN: Only essence and diesel provided
        conso = ConsommationVehiculeCreate(
            op_id=TEST_OP_ID,
            annee=2024,
            essence=ConsommationVehiculeByEnergieCreate(
                valeur=1200.0, nombre_vehicules=11
            ),
            diesel=ConsommationVehiculeByEnergieCreate(
                valeur=1800.0, nombre_vehicules=14
            ),
        )

        # THEN: Provided energies have values, others default to 0
        assert conso.essence.valeur == 1200.0
        assert conso.diesel.valeur == 1800.0
        assert conso.gaz.valeur == 0  # Default
        assert conso.electrique.valeur == 0  # Default

    def test_invalid_electrique_with_litre(self):
        """Test that électrique cannot use litre unit (business rule)."""
        # WHEN: Creating consumption with électrique using litre
        # THEN a ValueError is raised
        with pytest.raises(ValueError) as exc_info:
            ConsommationVehiculeCreate(
                op_id=TEST_OP_ID,
                annee=2024,
                electrique=ConsommationVehiculeByEnergieCreate(
                    valeur=5000.0,
                    unit=UniteConsommationEnum.litre,  # ❌ Invalid for électrique
                    nombre_vehicules=3,
                ),
            )
        assert "ne peut pas utiliser l'unité 'litre'" in str(exc_info.value)

    def test_invalid_annee_too_old(self):
        """Test that annee before 2021 is rejected."""
        # WHEN: Creating consumption with annee < 2021
        # THEN a ValidationError is raised
        with pytest.raises(ValidationError) as exc_info:
            ConsommationVehiculeCreate(
                op_id=TEST_OP_ID,
                annee=2020,  # ❌ Too old
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 2021" in str(err) for err in errors)

    def test_invalid_annee_too_far_future(self):
        """Test that annee beyond current year + 1 is rejected."""
        # GIVEN: Maximum allowed year
        max_annee = datetime.now().year + 1

        # WHEN: Creating consumption with annee > max_annee
        # THEN a ValueError is raised
        with pytest.raises(ValueError) as exc_info:
            ConsommationVehiculeCreate(
                op_id=TEST_OP_ID,
                annee=max_annee + 1,  # ❌ Too far in future
            )
        assert f"ne peut pas être supérieure à {max_annee}" in str(exc_info.value)

    def test_valid_annee_current_plus_one(self):
        """Test that current year + 1 is accepted (for data entry ahead)."""
        # GIVEN: Current year + 1
        next_year = datetime.now().year + 1

        # WHEN: Creating consumption for next year
        conso = ConsommationVehiculeCreate(
            op_id=TEST_OP_ID,
            annee=next_year,
        )

        # THEN: Validation passes
        assert conso.annee == next_year


class TestConsommationVehiculeUpdate:
    """Tests for ConsommationVehiculeUpdate schema (PATCH endpoint)."""

    def test_valid_update_one_energy(self):
        """Test valid partial update with one energy."""
        # GIVEN: Update only essence
        update = ConsommationVehiculeUpdate(
            essence=ConsommationVehiculeByEnergieCreate(
                valeur=1200.0, unit=UniteConsommationEnum.litre, nombre_vehicules=11
            ),
        )

        # THEN: Only essence is set, others are None
        assert update.essence is not None
        assert update.essence.valeur == 1200.0
        assert update.diesel is None
        assert update.gaz is None
        assert update.electrique is None

    def test_valid_update_multiple_energies(self):
        """Test valid partial update with multiple energies."""
        # GIVEN: Update diesel and électrique
        update = ConsommationVehiculeUpdate(
            diesel=ConsommationVehiculeByEnergieCreate(
                valeur=2500.0, unit=UniteConsommationEnum.litre, nombre_vehicules=18
            ),
            electrique=ConsommationVehiculeByEnergieCreate(
                valeur=6000.0, unit=UniteConsommationEnum.kwh, nombre_vehicules=4
            ),
        )

        # THEN: Provided energies are set, others are None
        assert update.diesel is not None
        assert update.diesel.valeur == 2500.0
        assert update.electrique is not None
        assert update.electrique.valeur == 6000.0
        assert update.essence is None
        assert update.gaz is None

    def test_invalid_update_no_energy(self):
        """Test that at least one energy must be provided for PATCH."""
        # WHEN: Creating update with no energies
        # THEN a ValueError is raised
        with pytest.raises(ValueError) as exc_info:
            ConsommationVehiculeUpdate()
        assert "Au moins une énergie doit être fournie" in str(exc_info.value)

    def test_invalid_electrique_with_litre_in_update(self):
        """Test that électrique cannot use litre in PATCH."""
        # WHEN: Updating électrique with litre unit
        # THEN a ValueError is raised
        with pytest.raises(ValueError) as exc_info:
            ConsommationVehiculeUpdate(
                electrique=ConsommationVehiculeByEnergieCreate(
                    valeur=5000.0,
                    unit=UniteConsommationEnum.litre,  # ❌ Invalid
                    nombre_vehicules=3,
                ),
            )
        assert "ne peut pas utiliser l'unité 'litre'" in str(exc_info.value)

    def test_valid_update_all_energies(self):
        """Test valid update with all 4 energies (full replacement via PATCH)."""
        # GIVEN: Update all 4 energies
        update = ConsommationVehiculeUpdate(
            essence=ConsommationVehiculeByEnergieCreate(
                valeur=1100.0, nombre_vehicules=10
            ),
            diesel=ConsommationVehiculeByEnergieCreate(
                valeur=1600.0, nombre_vehicules=13
            ),
            gaz=ConsommationVehiculeByEnergieCreate(valeur=600.0, nombre_vehicules=6),
            electrique=ConsommationVehiculeByEnergieCreate(
                valeur=5500.0, unit=UniteConsommationEnum.kwh, nombre_vehicules=4
            ),
        )

        # THEN: All energies are set
        assert update.essence is not None
        assert update.diesel is not None
        assert update.gaz is not None
        assert update.electrique is not None


class TestConsommationVehiculeSaisie:
    def test_year_beyond_next_one_is_rejected_at_validation(self):
        # GIVEN a year two years ahead
        annee = datetime.now().year + 2

        # WHEN validating an entry for that year
        with pytest.raises(ValidationError) as exc_info:
            ConsommationVehiculeSaisie(
                op_id=TEST_OP_ID,
                annee=annee,
                essence=ConsommationVehiculeByEnergieCreate(valeur=500.0),
            )

        # THEN it is refused before reaching the service
        assert "année courante + 1" in str(exc_info.value)

    def test_next_year_is_accepted(self):
        # GIVEN the upcoming year
        annee = datetime.now().year + 1

        # WHEN validating an entry for that year
        saisie = ConsommationVehiculeSaisie(
            op_id=TEST_OP_ID,
            annee=annee,
            essence=ConsommationVehiculeByEnergieCreate(valeur=500.0),
        )

        # THEN it is accepted
        assert saisie.annee == annee
