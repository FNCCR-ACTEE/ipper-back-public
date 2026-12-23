"""Vehicle energy type enum for vehicle consumption tracking.

Defines the energy types supported for vehicle consumption.
More precise than "type of vehicle" as it refers to the energy source.
"""

from enum import Enum


class EnergieVehiculeEnum(str, Enum):
    """Vehicle energy type for consumption tracking.

    Values:
        essence: Gasoline/petrol vehicles
        electrique: Electric vehicles
        diesel: Diesel vehicles
        gaz: GNR (Gaz Non-Routier) for professional vehicles
    """

    essence = "essence"
    electrique = "electrique"
    diesel = "diesel"
    gaz = "gaz"
