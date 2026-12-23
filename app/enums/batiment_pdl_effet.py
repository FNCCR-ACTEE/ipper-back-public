import enum


class BatimentPdlEffetEnum(enum.StrEnum):
    """Effect of a batiment deletion on one of its attached PDLs.

    - ``ligne_supprimee``: mono-site PDL in batiments mode, only the batiment's
      distribution row is removed (the PDL may become orphan).
    - ``bascule_mode_site``: multi-site PDL in batiments mode, switched to sites
      mode with one row per site holding the sum of its batiments.
    - ``aucun``: the PDL is not attached to the batiment (sites mode), nothing
      changes.
    """

    ligne_supprimee = "ligne_supprimee"
    bascule_mode_site = "bascule_mode_site"
    aucun = "aucun"
