import enum

from app.enums.grdf_droit_acces_etat import fold_grdf_label


class GrdfStatutControlePreuveEnum(enum.StrEnum):
    """Proof check status of a GRDF ADICT access right.

    Stored as the member name; ``libelle_grdf`` is the exact spelling of
    GRDF's ``statut_controle_preuve`` (Postman B2B PROD v1.9). ``None`` on a
    right means no proof was requested (no sampling).
    """

    en_attente = "en_attente"
    en_cours_de_verification = "en_cours_de_verification"
    verifiee_ok = "verifiee_ok"
    verifiee_ko = "verifiee_ko"

    @property
    def libelle_grdf(self) -> str:
        """Exact label used by the ADICT API."""
        return _LIBELLES_GRDF[self]

    @classmethod
    def from_grdf(cls, value: str | None) -> "GrdfStatutControlePreuveEnum | None":
        """Member of a GRDF label, tolerating case and accents; ``None`` for
        an empty or unknown label."""
        if not value:
            return None
        return _BY_FOLDED_LABEL.get(fold_grdf_label(value))


_LIBELLES_GRDF = {
    GrdfStatutControlePreuveEnum.en_attente: "Preuve en attente",
    GrdfStatutControlePreuveEnum.en_cours_de_verification: "Preuve en cours de vérification",
    GrdfStatutControlePreuveEnum.verifiee_ok: "Preuve Vérifiée OK",
    GrdfStatutControlePreuveEnum.verifiee_ko: "Preuve Vérifiée KO",
}
_BY_FOLDED_LABEL = {fold_grdf_label(label): s for s, label in _LIBELLES_GRDF.items()}
