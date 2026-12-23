from enum import Enum


class ConsommationSourceEnum(str, Enum):
    """Preferred source for a consommation_pdl row holding both values.

    - manuelle: the manually entered value (consommation) is retained
    - api: the API-retrieved value (consommation_api) is retained

    When no source is selected (NULL in DB), the manual value takes
    precedence over the API value in KPIs and aggregates.

    Validity is enforced both at the Python layer (Pydantic schemas) and
    by a DB CHECK constraint (ck_consommation_pdl_source_retenue_valide),
    since the set of values is fixed by design.
    """

    manuelle = "manuelle"
    api = "api"
