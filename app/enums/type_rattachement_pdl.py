import enum


class TypeRattachementPDLEnum(enum.StrEnum):
    """What a PDL's consumption is attached to.

    - sites_batiments: distributed over sites or buildings (distribution_pdl)
    - armoire_eclairage: public lighting PDL, attached to a lighting armoire
      (armoire_eclairage) and never distributed over a site

    Stored as a plain VARCHAR, validated in Python.
    """

    sites_batiments = "sites_batiments"
    armoire_eclairage = "armoire_eclairage"

    @property
    def label(self) -> str:
        """Name shown to the user (screens, error messages)."""
        return {
            "sites_batiments": "Sites et bâtiments",
            "armoire_eclairage": "Éclairage public",
        }[self.value]
