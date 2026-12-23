import enum


class StationMeteoOrigineEnum(enum.StrEnum):
    """Why a weather station is in the referential.

    - annexe_iii: listed in annexe III of the Operat decree
    - repli: fallback station chosen by IPPER for a closed annexe station

    Validated in Python only; stored as VARCHAR in DB.
    """

    annexe_iii = "annexe_iii"
    repli = "repli"
