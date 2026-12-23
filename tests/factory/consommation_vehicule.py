"""Factories for ConsommationVehicule wide table model."""

import factory

from app.enums.unite_consommation import UniteConsommationEnum
from app.models.consommation_vehicule import ConsommationVehicule

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory


class ConsommationVehiculeFactory(AsyncSQLAlchemyFactory):
    """Factory for ConsommationVehicule wide table model.

    Creates vehicle consumption records with all 4 energy types (essence, diesel, gaz, électrique).
    All fields have default values of 0 to represent "no consumption" for that energy.

    Default values provide realistic data for all 4 energies.
    Override specific energies as needed in tests.
    """

    class Meta:
        model = ConsommationVehicule

    # Metadata
    op_id = factory.LazyFunction(lambda: OrganismePublicFactory._meta.model().id)
    annee = 2024

    # Essence (gasoline) - default: 1000L, 10 vehicles
    essence_valeur = 1000.0
    essence_unit = UniteConsommationEnum.litre
    essence_nombre_vehicules = 10
    essence_kwh = 9100.0  # 1000L × 9.1 kWh/L

    # Diesel - default: 1500L, 12 vehicles
    diesel_valeur = 1500.0
    diesel_unit = UniteConsommationEnum.litre
    diesel_nombre_vehicules = 12
    diesel_kwh = 14550.0  # 1500L × 9.7 kWh/L

    # Gaz (GNR - non-road gas) - default: 300L, 4 vehicles
    gaz_valeur = 300.0
    gaz_unit = UniteConsommationEnum.litre
    gaz_nombre_vehicules = 4
    gaz_kwh = 2790.0  # 300L × 9.3 kWh/L

    # Électrique (electric) - default: 5000 kWh, 8 vehicles
    electrique_valeur = 5000.0
    electrique_unit = UniteConsommationEnum.kwh
    electrique_nombre_vehicules = 8
    electrique_kwh = 5000.0  # Direct kWh (no conversion)

    # Total kWh (sum of all 4 energies)
    consommation_kwh_totale = 31440.0  # 9100 + 14550 + 2790 + 5000


class ConsommationVehiculeZeroFactory(AsyncSQLAlchemyFactory):
    """Factory for ConsommationVehicule with all energies at zero.

    Useful for testing empty/new records or scenarios with no consumption.
    """

    class Meta:
        model = ConsommationVehicule

    # Metadata
    op_id = factory.LazyFunction(lambda: OrganismePublicFactory._meta.model().id)
    annee = 2024

    # All energies at zero
    essence_valeur = 0.0
    essence_unit = UniteConsommationEnum.litre
    essence_nombre_vehicules = 0
    essence_kwh = 0.0

    diesel_valeur = 0.0
    diesel_unit = UniteConsommationEnum.litre
    diesel_nombre_vehicules = 0
    diesel_kwh = 0.0

    gaz_valeur = 0.0
    gaz_unit = UniteConsommationEnum.litre
    gaz_nombre_vehicules = 0
    gaz_kwh = 0.0

    electrique_valeur = 0.0
    electrique_unit = UniteConsommationEnum.kwh
    electrique_nombre_vehicules = 0
    electrique_kwh = 0.0

    consommation_kwh_totale = 0.0
