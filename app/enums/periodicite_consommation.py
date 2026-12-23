import enum


class PeriodiciteConsommationEnum(enum.StrEnum):
    """Period covered by one ``consommation_pdl`` row.

    - mensuelle: the row is the consumption of its (annee, mois)
    - annuelle: the row is the total of the whole year, stored on ``mois = 1``
      (imported Operat totals)

    Validated in Python only; stored as VARCHAR in DB.
    """

    mensuelle = "mensuelle"
    annuelle = "annuelle"
