from enum import Enum


class PDLDeletionMotifEnum(str, Enum):
    """Reason for permanently deleting a PDL.

    V1 exposes a single active motive ("PDL créé par erreur"); the other
    motives of the deletion flow ("compteur déposé ou résilié", "bâtiment
    vendu ou démoli") are out of scope and will be added once activated.
    """

    creation_erreur = "creation_erreur"
