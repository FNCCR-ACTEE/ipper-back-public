"""Unit tests for vehicle consumption service helper functions - Wide table design.

Tests for calculate_kwh() helper function covering:
- Direct kWh (no conversion needed)
- Litres with ADEME energy factors (essence, diesel, gaz)
- Zero consumption handling
- Rounding precision
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.constants.audit import ENTITY_CONSOMMATION_VEHICULE
from app.constants.energie import LITERS_TO_KWH_RATE
from app.enums.energie_vehicule import EnergieVehiculeEnum
from app.enums.unite_consommation import UniteConsommationEnum
from app.services.consommation_vehicule import calculate_kwh, delete_one


_MOD = "app.services.consommation_vehicule"


class TestCalculateKwh:
    """Test suite for calculate_kwh() helper function."""

    def test_direct_kwh_no_conversion(self):
        """Test: Direct kWh input requires no conversion.

        GIVEN: 1000.0 kWh for electric vehicle
        WHEN: calculate_kwh is called
        THEN: Returns same value (1000.0 kWh)
        """
        # WHEN
        kwh = calculate_kwh(
            valeur=1000.0,
            unit=UniteConsommationEnum.kwh,
            energie=EnergieVehiculeEnum.electrique,
        )

        # THEN
        assert kwh == 1000.0

    def test_direct_kwh_with_decimals(self):
        """Test: Direct kWh values are rounded to 2 decimal places.

        GIVEN: kWh value with many decimal places
        WHEN: calculate_kwh is called
        THEN: Value is rounded to 2 decimal places
        """
        # WHEN
        kwh = calculate_kwh(
            valeur=1234.56789,
            unit=UniteConsommationEnum.kwh,
            energie=EnergieVehiculeEnum.electrique,
        )

        # THEN
        assert kwh == 1234.57

    def test_direct_kwh_zero(self):
        """Test: Zero kWh returns 0.0.

        GIVEN: 0 kWh (no consumption)
        WHEN: calculate_kwh is called
        THEN: Returns 0.0
        """
        # WHEN
        kwh = calculate_kwh(
            valeur=0,
            unit=UniteConsommationEnum.kwh,
            energie=EnergieVehiculeEnum.electrique,
        )

        # THEN
        assert kwh == 0.0

    def test_litre_to_kwh_diesel(self):
        """Test: Litres diesel with ADEME energy factor (9.7 kWh/L).

        GIVEN: 1000 L diesel
        WHEN: calculate_kwh is called
        THEN: Uses ADEME energy factor → 9700.0 kWh
        """
        # GIVEN
        valeur = 1000.0
        energie = EnergieVehiculeEnum.diesel

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN
        expected_kwh = round(valeur * LITERS_TO_KWH_RATE[energie], 2)
        assert kwh == expected_kwh
        assert kwh == 9700.0  # 1000 L × 9.7 kWh/L

    def test_litre_to_kwh_essence(self):
        """Test: Litres essence with ADEME energy factor (9.1 kWh/L).

        GIVEN: 1000 L essence
        WHEN: calculate_kwh is called
        THEN: Uses ADEME energy factor → 9100.0 kWh
        """
        # GIVEN
        valeur = 1000.0
        energie = EnergieVehiculeEnum.essence

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN
        expected_kwh = round(valeur * LITERS_TO_KWH_RATE[energie], 2)
        assert kwh == expected_kwh
        assert kwh == 9100.0  # 1000 L × 9.1 kWh/L

    def test_litre_to_kwh_gaz(self):
        """Test: Litres GNR with ADEME energy factor (9.3 kWh/L).

        GIVEN: 1000 L gaz (GNR - Gaz Non Routier)
        WHEN: calculate_kwh is called
        THEN: Uses ADEME energy factor → 9300.0 kWh
        """
        # GIVEN
        valeur = 1000.0
        energie = EnergieVehiculeEnum.gaz

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN
        expected_kwh = round(valeur * LITERS_TO_KWH_RATE[energie], 2)
        assert kwh == expected_kwh
        assert kwh == 9300.0  # 1000 L × 9.3 kWh/L

    def test_litre_to_kwh_zero(self):
        """Test: Zero litres returns 0.0.

        GIVEN: 0 L (no consumption)
        WHEN: calculate_kwh is called
        THEN: Returns 0.0 (early return optimization)
        """
        # WHEN
        kwh = calculate_kwh(
            valeur=0,
            unit=UniteConsommationEnum.litre,
            energie=EnergieVehiculeEnum.diesel,
        )

        # THEN
        assert kwh == 0.0

    def test_litre_to_kwh_with_decimals(self):
        """Test: Litres with decimal values are properly converted and rounded.

        GIVEN: 1234.56 L diesel
        WHEN: calculate_kwh is called
        THEN: Conversion is accurate and rounded to 2 decimals
        """
        # GIVEN
        valeur = 1234.56
        energie = EnergieVehiculeEnum.diesel

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN: 1234.56 L × 9.7 kWh/L = 11975.232 → 11975.23
        assert kwh == 11975.23

    def test_rounding_precision_litres(self):
        """Test: Litre conversions are rounded to 2 decimal places.

        GIVEN: Values that would produce >2 decimal places
        WHEN: calculate_kwh is called
        THEN: Results are rounded to 2 decimal places
        """
        # GIVEN
        valeur = 123.456
        energie = EnergieVehiculeEnum.essence  # 9.1 kWh/L

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN: 123.456 × 9.1 = 1123.4496 → 1123.45
        assert kwh == 1123.45

    def test_all_energies_have_conversion_rates(self):
        """Test: All energy types have defined conversion rates.

        GIVEN: All energy types (essence, diesel, gaz, électrique)
        WHEN: calculate_kwh is called for each
        THEN: No KeyError (all rates defined in LITERS_TO_KWH_RATE)
        """
        # GIVEN
        all_energies = [
            EnergieVehiculeEnum.essence,
            EnergieVehiculeEnum.diesel,
            EnergieVehiculeEnum.gaz,
            EnergieVehiculeEnum.electrique,
        ]

        # WHEN/THEN: No KeyError raised
        for energie in all_energies:
            if energie == EnergieVehiculeEnum.electrique:
                # Electric uses kwh directly
                kwh = calculate_kwh(
                    valeur=1000.0,
                    unit=UniteConsommationEnum.kwh,
                    energie=energie,
                )
                assert kwh == 1000.0
            else:
                # Others convert from litres
                kwh = calculate_kwh(
                    valeur=1000.0,
                    unit=UniteConsommationEnum.litre,
                    energie=energie,
                )
                assert kwh > 0  # Should have valid conversion

    def test_large_values(self):
        """Test: Large values are handled correctly.

        GIVEN: Very large consumption value
        WHEN: calculate_kwh is called
        THEN: Calculation is accurate with proper rounding
        """
        # GIVEN
        valeur = 999999.99
        energie = EnergieVehiculeEnum.diesel  # 9.7 kWh/L

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN: 999999.99 × 9.7 = 9699999.903 → 9699999.90
        assert kwh == 9699999.90

    def test_small_values(self):
        """Test: Small values are handled correctly.

        GIVEN: Very small consumption value
        WHEN: calculate_kwh is called
        THEN: Calculation is accurate with proper rounding
        """
        # GIVEN
        valeur = 0.01
        energie = EnergieVehiculeEnum.essence  # 9.1 kWh/L

        # WHEN
        kwh = calculate_kwh(
            valeur=valeur,
            unit=UniteConsommationEnum.litre,
            energie=energie,
        )

        # THEN: 0.01 × 9.1 = 0.091 → 0.09
        assert kwh == 0.09


@pytest.mark.asyncio
class TestDeleteOne:
    """Audit trail of delete_one: the DELETE entry carries a copy of the row
    captured before the DELETE (IS-1278)."""

    @patch(f"{_MOD}.extract_values", return_value={"annee": 2024, "kwh_total": 820.5})
    @patch(f"{_MOD}.log_delete_audit", new_callable=AsyncMock)
    @patch(f"{_MOD}.get_op_name_by_id", new_callable=AsyncMock)
    async def test_delete_one_returns_true_and_audits_snapshot(
        self, mock_resolve_op, mock_log_delete, mock_extract
    ):
        """GIVEN an existing vehicle consumption
        WHEN delete_one is called
        THEN True is returned and the DELETE audit carries the row snapshot
        captured before the DELETE (IS-1278)."""
        mock_resolve_op.return_value = "Mairie de Test"
        consumption = MagicMock()
        consumption.id = "test-id"
        consumption.annee = 2024
        consumption.op_id = "219400801"
        db = AsyncMock()
        db.execute.return_value = MagicMock(rowcount=1)

        result = await delete_one(db, consumption)

        assert result is True
        db.commit.assert_awaited_once()
        mock_extract.assert_called_once_with(consumption)
        mock_log_delete.assert_awaited_once_with(
            entity_type=ENTITY_CONSOMMATION_VEHICULE,
            entity_id="test-id",
            entity_name="pour l'année 2024",
            old_values={"annee": 2024, "kwh_total": 820.5},
            op_id="219400801",
            op_name="Mairie de Test",
        )

    @patch(f"{_MOD}.extract_values", return_value={})
    @patch(f"{_MOD}.log_delete_audit", new_callable=AsyncMock)
    @patch(f"{_MOD}.get_op_name_by_id", new_callable=AsyncMock)
    async def test_delete_one_returns_false_and_logs_nothing_when_not_found(
        self, mock_resolve_op, mock_log_delete, _mock_extract
    ):
        """GIVEN a consumption whose row no longer exists
        WHEN delete_one is called
        THEN False is returned and no DELETE audit is written."""
        mock_resolve_op.return_value = "Mairie de Test"
        consumption = MagicMock()
        consumption.id = "missing-id"
        consumption.annee = 2024
        consumption.op_id = "219400801"
        db = AsyncMock()
        db.execute.return_value = MagicMock(rowcount=0)

        result = await delete_one(db, consumption)

        assert result is False
        mock_log_delete.assert_not_awaited()
