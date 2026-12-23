from enum import Enum


class LivraisonSourceEnum(str, Enum):
    """Source of a livraison_pdl row.

    - manuelle: the delivery was manually entered by a user

    Only manual entry exists for now; the enum is meant to grow when other
    sources (API, import) are added.

    Validity is enforced both at the Python layer and by a DB CHECK
    constraint (ck_livraison_pdl_source_valide), since the set of values
    is fixed by design.
    """

    manuelle = "manuelle"
