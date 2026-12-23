import enum


class GrdfFrequenceReleveEnum(enum.StrEnum):
    """Meter reading frequency of a GRDF PCE
    (``donnees_techniques.caracteristiques_compteur.frequence``, swagger B2B
    PROD v1.9).

    ``code_grdf`` is GRDF's own code, the value stored in
    ``pdl_gaznaturel.frequence_releve`` (VARCHAR(2) with a CHECK constraint)
    and exposed by the API.

    - semestrielle (6M): read twice a year, not a communicating meter
    - mensuelle (1M): Gazpar, monthly published index, daily informative data
    - mensuelle_telereleve (MM): monthly remote reading (large meters)
    - journaliere (JJ): daily remote reading (large meters)
    """

    semestrielle = "semestrielle"
    mensuelle = "mensuelle"
    mensuelle_telereleve = "mensuelle_telereleve"
    journaliere = "journaliere"

    @property
    def code_grdf(self) -> str:
        """Exact code used by the ADICT API and stored in the database."""
        return _CODES_GRDF[self]

    @property
    def est_communicant(self) -> bool:
        """True when the meter is read remotely (every frequency but 6M)."""
        return self is not GrdfFrequenceReleveEnum.semestrielle

    @classmethod
    def from_grdf(cls, value: str | None) -> "GrdfFrequenceReleveEnum | None":
        """Member of a GRDF code; ``None`` for an empty or unknown code."""
        if not value:
            return None
        return _FREQUENCES_BY_CODE.get(value.strip().upper())


_CODES_GRDF = {
    GrdfFrequenceReleveEnum.semestrielle: "6M",
    GrdfFrequenceReleveEnum.mensuelle: "1M",
    GrdfFrequenceReleveEnum.mensuelle_telereleve: "MM",
    GrdfFrequenceReleveEnum.journaliere: "JJ",
}
_FREQUENCES_BY_CODE = {code: frequence for frequence, code in _CODES_GRDF.items()}
