"""Energy conversion constants.

Two independent tables:

- ``LITERS_TO_KWH_RATE``: vehicle fuels, litre → kWh (ADEME lower heating
  values, simplified);
- ``UNIT_TO_KWH_RATE``: PDL energies, purchase unit → kWh of final energy
  (annexe I of the decree of 10 April 2020, the Operat table), read through
  ``kwh_rate`` / ``to_kwh``.

Sources:
- Base Carbone ADEME: Energy factors for fuels
- CITEPA: Emission factors guide
- Légifrance, arrêté du 10 avril 2020, annexe I (version 2024-02-01)
"""

from app.enums.energie_vehicule import EnergieVehiculeEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.source_donnee import SourceDonneeEnum


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ENERGY CONVERSION FACTORS FROM LITERS TO KILOWATTHEURES (kWh/L)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

LITERS_TO_KWH_RATE: dict[EnergieVehiculeEnum, float] = {
    EnergieVehiculeEnum.essence: 9.1,  # kWh/L - ADEME: 44.0 GJ/T × 0.747 kg/L
    EnergieVehiculeEnum.diesel: 9.7,  # kWh/L - ADEME: 42.6 GJ/T × 0.832 kg/L (was 9.8, adjusted)
    EnergieVehiculeEnum.gaz: 9.3,  # kWh/L - GNR (Gaz Non-Routier), adjusted from GPL
    EnergieVehiculeEnum.electrique: 1.0,  # kWh/kWh - No conversion needed
}
"""Energy conversion factors by fuel type.

Allows conversion of fuel in liters to energy in kWh.
Based on the lower heating value (LHV) - Pouvoir Calorifique Inférieur (PCI) - of each fuel.

Source: ADEME Base Carbone
https://prod-basecarbonesolo.ademe-dri.fr/documentation/UPLOAD_DOC_FR/index.htm?pci_et_masse_volumique.htm

Calculation example (Diesel):
    PCI_massique = 42.6 GJ/T (OMINEA France)
    masse_volumique = 0.832 kg/L (832 kg/m³)

    PCI_volumique = 42.6 × 0.832 × 0.27778
                  = 9.84 kWh/L (rounded to 9.7 for consistency)

Notes:
    - Only 4 energy types supported: essence, diesel, gaz, électrique
    - No more ethanol_e85 or gpl in simplified version
    - Electric vehicles use kWh directly (factor = 1.0)
"""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# PDL ENERGIES: PURCHASE UNIT → kWh OF FINAL ENERGY (PCI)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

UNIT_TO_KWH_RATE_VERSION = "annexe-I-2024-02-01"
"""Version of the regulatory table carried by ``UNIT_TO_KWH_RATE``.

Annexe I of the decree of 10 April 2020 (NOR TREL2005751A) in the version in
force since 1 February 2024 (decree of 28 November 2023, art. 7):
https://www.legifrance.gouv.fr/loda/article_lc/LEGIARTI000048547886
"""

UNIT_TO_KWH_RATE: dict[tuple[EnergyTypeEnum, EnergyStorageUnitEnum], float] = {
    (EnergyTypeEnum.electricite, EnergyStorageUnitEnum.kwh): 1.0,
    # kWh PCS billed by the suppliers and returned by GRDF → kWh PCI
    (EnergyTypeEnum.gaz_naturel, EnergyStorageUnitEnum.kwh): 0.90,
    (EnergyTypeEnum.rcu, EnergyStorageUnitEnum.kwh): 0.77,
    (EnergyTypeEnum.rfu, EnergyStorageUnitEnum.kwh): 0.25,
    (EnergyTypeEnum.gaz_naturel_liquefie, EnergyStorageUnitEnum.kg): 12.553,
    (EnergyTypeEnum.propane, EnergyStorageUnitEnum.kg): 12.66,
    (EnergyTypeEnum.propane, EnergyStorageUnitEnum.m3): 23.7,
    (EnergyTypeEnum.butane, EnergyStorageUnitEnum.kg): 12.57,
    (EnergyTypeEnum.butane, EnergyStorageUnitEnum.m3): 30.45,
    (EnergyTypeEnum.fioul_domestique, EnergyStorageUnitEnum.litre): 9.97,
    # (charbon_agglomeres_briquettes, kg): 8.889 once IS-2070 lets coal be
    # recorded in kg; the enum has no houille (7.222) nor GNR (9.81) member.
    (EnergyTypeEnum.plaquettes_industrie, EnergyStorageUnitEnum.kg): 2.2,
    (EnergyTypeEnum.plaquettes_forestieres, EnergyStorageUnitEnum.kg): 2.7,
    (EnergyTypeEnum.pellets, EnergyStorageUnitEnum.kg): 4.6,
    (EnergyTypeEnum.bois_buches, EnergyStorageUnitEnum.stere): 1680.0,
}
"""kWh of final energy (PCI) per purchase unit of each PDL energy.

Values of annexe I of the decree of 10 April 2020, the same table Operat
applies when a quantity is entered in its purchase unit. The table only
holds the rates **currently in force**: a change of rate applies to the
whole history (product decision, IS-2036), so a new decree is a change of
this constant and of ``UNIT_TO_KWH_RATE_VERSION``, never a migration nor a
per-row stored factor. Every conversion happens at read time.

Resolution order (see ``kwh_rate``): a kWh quantity of a PDL imported from
Operat is already final energy and passes through (Operat applies this very
table before publishing); otherwise the (energy, unit) pair of the table;
otherwise a quantity already in kWh passes through (off-network PDL whose
user chose kWh, ``autres_combustibles_fossiles``, coal forced to kWh until
IS-2070); otherwise no rate (GNL and network gas in m³, not given by the
decree).
"""


def kwh_rate(
    type_energie: str, unit: str, *, source: str | None = None
) -> float | None:
    """Rate turning one ``unit`` of ``type_energie`` into kWh of final energy.

    ``source`` is the origin of the PDL (``SourceDonneeEnum``): the kWh of a
    PDL imported from Operat are already final energy (PCI) and are never
    converted again, whatever the energy. ``None`` when the decree gives no
    rate for the pair and the quantity is not already in kWh, and for an
    unknown energy or unit.
    """
    try:
        key = (EnergyTypeEnum(type_energie), EnergyStorageUnitEnum(unit))
    except ValueError:
        return None
    if source == SourceDonneeEnum.operat and key[1] is EnergyStorageUnitEnum.kwh:
        return 1.0
    rate = UNIT_TO_KWH_RATE.get(key)
    if rate is not None:
        return rate
    if key[1] is EnergyStorageUnitEnum.kwh:
        return 1.0
    return None


def to_kwh(
    type_energie: str, unit: str, quantite: float, *, source: str | None = None
) -> float | None:
    """Final energy (kWh PCI) of ``quantite`` of ``type_energie`` bought in ``unit``.

    ``None`` when ``kwh_rate`` has no rate for the pair (``source`` is the
    PDL origin, see ``kwh_rate``). Not rounded: the callers sum the
    converted rows first and round once.
    """
    rate = kwh_rate(type_energie, unit, source=source)
    return None if rate is None else quantite * rate
