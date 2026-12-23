import enum
import unicodedata


def fold_grdf_label(value: str) -> str:
    """Case- and accent-insensitive key of a GRDF label ("Révoquée" -> "revoquee")."""
    decomposed = unicodedata.normalize("NFKD", value.strip().casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


class GrdfDroitAccesEtatEnum(enum.StrEnum):
    """State of a GRDF ADICT access right.

    Stored as the member name; ``libelle_grdf`` is the exact spelling of
    GRDF's ``etat_droit_acces`` (swagger B2B PROD v1.9).

    - a_valider: declared, waiting for the holder (a legal entity is only
      informed by email and the right turns active after 2 days of silence)
    - active: data can be collected
    - a_reverifier: GRDF asks for a new check of the right
    - refusee: refused by a natural person holder (no answer within 3 days)
    - revoquee: revoked by the holder or by the third party
    - obsolete: closed by GRDF (meter out of service, holder change...)
    """

    a_valider = "a_valider"
    active = "active"
    a_reverifier = "a_reverifier"
    refusee = "refusee"
    revoquee = "revoquee"
    obsolete = "obsolete"

    @property
    def libelle_grdf(self) -> str:
        """Exact label used by the ADICT API."""
        return _LIBELLES_GRDF[self]

    @property
    def is_terminal(self) -> bool:
        """True when the right can never become usable again."""
        return self not in ETATS_NON_TERMINAUX

    @classmethod
    def from_grdf(cls, value: str | None) -> "GrdfDroitAccesEtatEnum | None":
        """Member of a GRDF label, tolerating case and accents; ``None`` for
        an empty or unknown label."""
        if not value:
            return None
        return _ETATS_BY_FOLDED_LABEL.get(fold_grdf_label(value))


_LIBELLES_GRDF = {
    GrdfDroitAccesEtatEnum.a_valider: "A valider",
    GrdfDroitAccesEtatEnum.active: "Active",
    GrdfDroitAccesEtatEnum.a_reverifier: "A revérifier",
    GrdfDroitAccesEtatEnum.refusee: "Refusée",
    GrdfDroitAccesEtatEnum.revoquee: "Révoquée",
    GrdfDroitAccesEtatEnum.obsolete: "Obsolète",
}
_ETATS_BY_FOLDED_LABEL = {
    fold_grdf_label(label): etat for etat, label in _LIBELLES_GRDF.items()
}

#: States in which an access right is still alive: at most one per PDL
#: (partial unique index ``uq_grdf_droit_acces_pdl_non_terminal``).
ETATS_NON_TERMINAUX: frozenset[GrdfDroitAccesEtatEnum] = frozenset(
    {
        GrdfDroitAccesEtatEnum.a_valider,
        GrdfDroitAccesEtatEnum.active,
        GrdfDroitAccesEtatEnum.a_reverifier,
    }
)
