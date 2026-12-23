import enum


class AjustementMethodeEnum(enum.StrEnum):
    """How a climatic adjustment factor was obtained.

    - calcul_dju: computed by IPPER from the degree-days of the site's station
    - operat_import: factor of the Operat export supplied by the data team

    Validated in Python only; stored as VARCHAR in DB.
    """

    calcul_dju = "calcul_dju"
    operat_import = "operat_import"
