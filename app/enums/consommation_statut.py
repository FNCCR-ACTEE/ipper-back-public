from enum import Enum


class ConsommationStatutEnum(str, Enum):
    """Computed status of a consommation_pdl row exposed in API responses.

    Purely derived from the row's values — there is no DB column. Each
    value drives one front-end "Source" tag (wording adapted per
    apiProvider: Enedis / GRDF). A row always holds at least one value
    (DB check constraint): missing months are not stored, the front-end
    computes them over its 36-month window.
    - conflit: manual and API values both present, differ, and no source
      has been selected yet — "Conflit" tag
    - manuelle: the effective value is the manually entered one, with no
      API value overridden — "Saisie manuelle" tag. A manual value equal
      to the API value with no arbitration also lands here (no conflict)
    - correction_manuelle: the manual value was selected over an existing
      API value, explicitly (arbitration) or implicitly (manual entry on a
      row previously retained 'api') — "Correction manuelle" tag
    - api: the effective value is the API-retrieved one — provider tag
      ("Enedis", "GRDF")
    """

    conflit = "conflit"
    manuelle = "manuelle"
    correction_manuelle = "correction_manuelle"
    api = "api"
