import enum


class StatutNormaleEnum(enum.StrEnum):
    """Reliability of the 2001-2020 normal of a weather station.

    - complete: 20 complete years
    - partielle: 10 to 19 complete years, the normal is computed and flagged
    - insuffisante: fewer than 10 complete years, no normal, no adjustment

    Validated in Python only; stored as VARCHAR in DB.
    """

    complete = "complete"
    partielle = "partielle"
    insuffisante = "insuffisante"
