import enum


class SaisieMasseStatutEnum(enum.StrEnum):
    """Per-item outcome of a bulk entry (consumptions or deliveries of a PDL).

    Simulation statuses (nothing written yet):
    - a_creer: the item will be created on confirmation
    - deja_presente: a manual consumption already covers the month
    - telereleve_en_conflit: a telemetered consumption already covers the month
    - doublon_possible: same date and quantity as an existing delivery or as
      another item of the same call
    - invalide: a business rule rejects the item (message gives the reason)

    Confirmation statuses:
    - creee: the item was created
    - ignoree: the item was left out (already covered, or a possible duplicate)
    """

    a_creer = "a_creer"
    deja_presente = "deja_presente"
    telereleve_en_conflit = "telereleve_en_conflit"
    doublon_possible = "doublon_possible"
    invalide = "invalide"
    creee = "creee"
    ignoree = "ignoree"


class ConsommationCorrectionActionEnum(enum.StrEnum):
    """What the correction of a PDL consumption month did to the row.

    - creee: no row existed, a manual entry was created
    - corrigee: the manual value of the row was updated
    - arbitree: the row held a telemetered value with no retained source, the
      manual value was retained through an arbitration
    """

    creee = "creee"
    corrigee = "corrigee"
    arbitree = "arbitree"
