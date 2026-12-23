"""Enum for vehicle consumption units."""

import enum


class UniteConsommationEnum(enum.StrEnum):
    """Units of measure for vehicle consumption.
    Liters of fuel consumed (essence, diesel, gaz) or kWh consumed (électrique).
    """

    litre = "litre"  # Liters of fuel consumed (essence, diesel, gaz)
    kwh = "kwh"  # Kilowattheures consumed (électrique)
