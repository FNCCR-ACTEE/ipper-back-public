import enum


class DistributionModeEnum(enum.StrEnum):
    """Mode of a PDL distribution (uniform across all rows of a PDL)."""

    sites = "sites"
    batiments = "batiments"
