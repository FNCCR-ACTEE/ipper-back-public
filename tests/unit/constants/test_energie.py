"""Unit tests for the final-energy conversion table (annexe I of the decree
of 10 April 2020) and its resolution rules."""

import pytest

from app.constants.energie import (
    UNIT_TO_KWH_RATE,
    UNIT_TO_KWH_RATE_VERSION,
    kwh_rate,
    to_kwh,
)
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum


# Every line of annexe I that maps onto an IPPER energy and unit.
ANNEXE_I = [
    (EnergyTypeEnum.electricite, EnergyStorageUnitEnum.kwh, 1.0),
    (EnergyTypeEnum.gaz_naturel, EnergyStorageUnitEnum.kwh, 0.90),
    (EnergyTypeEnum.rcu, EnergyStorageUnitEnum.kwh, 0.77),
    (EnergyTypeEnum.rfu, EnergyStorageUnitEnum.kwh, 0.25),
    (EnergyTypeEnum.gaz_naturel_liquefie, EnergyStorageUnitEnum.kg, 12.553),
    (EnergyTypeEnum.propane, EnergyStorageUnitEnum.kg, 12.66),
    (EnergyTypeEnum.propane, EnergyStorageUnitEnum.m3, 23.7),
    (EnergyTypeEnum.butane, EnergyStorageUnitEnum.kg, 12.57),
    (EnergyTypeEnum.butane, EnergyStorageUnitEnum.m3, 30.45),
    (EnergyTypeEnum.fioul_domestique, EnergyStorageUnitEnum.litre, 9.97),
    (EnergyTypeEnum.plaquettes_industrie, EnergyStorageUnitEnum.kg, 2.2),
    (EnergyTypeEnum.plaquettes_forestieres, EnergyStorageUnitEnum.kg, 2.7),
    (EnergyTypeEnum.pellets, EnergyStorageUnitEnum.kg, 4.6),
    (EnergyTypeEnum.bois_buches, EnergyStorageUnitEnum.stere, 1680.0),
]


class TestUnitToKwhRateTable:
    """The constant itself: content and version."""

    def test_version_identifies_the_decree_in_force(self):
        """GIVEN the table version
        WHEN read
        THEN it names annexe I in its 2024-02-01 version."""
        assert UNIT_TO_KWH_RATE_VERSION == "annexe-I-2024-02-01"

    @pytest.mark.parametrize(("energie", "unit", "rate"), ANNEXE_I)
    def test_every_line_of_annexe_i_is_in_the_table(self, energie, unit, rate):
        """GIVEN a line of annexe I
        WHEN looked up in the table
        THEN its rate is the one of the decree."""
        assert UNIT_TO_KWH_RATE[(energie, unit)] == rate

    def test_table_has_no_extra_line(self):
        """GIVEN the table
        WHEN compared with annexe I
        THEN it holds exactly the lines of the decree (coal in kg waits for IS-2070)."""
        assert set(UNIT_TO_KWH_RATE) == {(e, u) for e, u, _ in ANNEXE_I}


class TestKwhRate:
    """Resolution rules, in order: Operat kWh, table, kWh pass-through, none."""

    @pytest.mark.parametrize(
        "energie",
        [
            EnergyTypeEnum.gaz_naturel,
            EnergyTypeEnum.rcu,
            EnergyTypeEnum.rfu,
            EnergyTypeEnum.electricite,
            EnergyTypeEnum.pellets,
        ],
    )
    def test_rule_0_operat_kwh_are_already_final_energy(self, energie):
        """GIVEN a PDL imported from Operat, whose kWh are already final energy
        WHEN the rate is resolved
        THEN it is 1 even for network gas, heat and cold, never converted twice."""
        assert kwh_rate(energie.value, "kwh", source="operat") == 1.0

    def test_rule_0_only_applies_to_kwh(self):
        """GIVEN an Operat PDL whose unit is not kWh (not produced today)
        WHEN the rate is resolved
        THEN the table applies as for any other source."""
        assert kwh_rate("pellets", "kg", source="operat") == 4.6

    @pytest.mark.parametrize("source", [None, "utilisateur", "urbs", "bdnb"])
    def test_rule_0_leaves_the_other_sources_to_the_table(self, source):
        """GIVEN a network gas PDL of any source but Operat
        WHEN the rate is resolved
        THEN its kWh are PCS and the table converts them."""
        assert kwh_rate("gaz_naturel", "kwh", source=source) == 0.90

    @pytest.mark.parametrize(("energie", "unit", "rate"), ANNEXE_I)
    def test_rule_1_pair_of_the_table(self, energie, unit, rate):
        """GIVEN an (energy, unit) pair of annexe I
        WHEN the rate is resolved
        THEN the table wins."""
        assert kwh_rate(energie.value, unit.value) == rate

    def test_rule_1_network_gas_in_kwh_is_not_a_pass_through(self):
        """GIVEN network gas, whose kWh are billed in PCS
        WHEN the rate is resolved
        THEN it is 0.90, not 1: the table takes precedence over the kWh rule."""
        assert kwh_rate("gaz_naturel", "kwh") == 0.90

    @pytest.mark.parametrize(
        "energie",
        [
            EnergyTypeEnum.fioul_domestique,
            EnergyTypeEnum.propane,
            EnergyTypeEnum.pellets,
            EnergyTypeEnum.bois_buches,
            EnergyTypeEnum.autres_combustibles_fossiles,
            EnergyTypeEnum.charbon_agglomeres_briquettes,
        ],
    )
    def test_rule_2_off_network_entered_in_kwh_passes_through(self, energie):
        """GIVEN an off-network energy entered in kWh (user choice or forced unit)
        WHEN the rate is resolved
        THEN it is 1: the user's conversion is trusted."""
        assert kwh_rate(energie.value, "kwh") == 1.0

    def test_rule_3_gnl_in_m3_has_no_rate(self):
        """GIVEN GNL in m³, allowed by IPPER but absent from the decree
        WHEN the rate is resolved
        THEN there is none."""
        assert kwh_rate("gaz_naturel_liquefie", "m3") is None

    def test_rule_3_network_gas_in_m3_has_no_rate(self):
        """GIVEN network gas in m³, allowed by IPPER but absent from the decree
        WHEN the rate is resolved
        THEN there is none (until IS-2037)."""
        assert kwh_rate("gaz_naturel", "m3") is None

    @pytest.mark.parametrize(
        ("energie", "unit"),
        [("fioul_domestique", "stere"), ("inconnu", "litre"), ("propane", "baril")],
    )
    def test_unknown_pair_energy_or_unit_has_no_rate(self, energie, unit):
        """GIVEN a pair the decree does not give, an unknown energy or unit
        WHEN the rate is resolved
        THEN there is none, without raising."""
        assert kwh_rate(energie, unit) is None


class TestToKwh:
    """Quantity conversion built on ``kwh_rate``."""

    def test_network_gas_is_converted_from_pcs_to_pci(self):
        """GIVEN 1 000 kWh PCS of network gas
        WHEN converted
        THEN 900 kWh PCI come out."""
        assert to_kwh("gaz_naturel", "kwh", 1000.0) == pytest.approx(900.0)

    def test_litres_of_fioul_use_the_decree_rate(self):
        """GIVEN 1 000 L of fioul domestique
        WHEN converted
        THEN the annexe I rate applies, unrounded."""
        assert to_kwh("fioul_domestique", "litre", 1000.0) == pytest.approx(9970.0)

    def test_electricity_passes_through(self):
        """GIVEN a quantity of electricity in kWh
        WHEN converted
        THEN it is unchanged."""
        assert to_kwh(EnergyTypeEnum.electricite.value, "kwh", 120.0) == 120.0

    def test_operat_gas_is_not_converted_again(self):
        """GIVEN 1 000 kWh of network gas on a PDL imported from Operat
        WHEN converted
        THEN they stay 1 000 kWh of final energy."""
        assert to_kwh("gaz_naturel", "kwh", 1000.0, source="operat") == 1000.0

    def test_pair_without_rate_cannot_be_converted(self):
        """GIVEN a pair without a rate
        WHEN converted
        THEN the result is None."""
        assert to_kwh("gaz_naturel_liquefie", "m3", 1.0) is None
        assert to_kwh("gaz_naturel", "m3", 1.0) is None
        assert to_kwh("inconnu", "litre", 1.0) is None
