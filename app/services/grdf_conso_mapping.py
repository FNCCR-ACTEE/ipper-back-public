"""Monthly aggregation of the GRDF ADICT consumption streams (pure, no I/O).

GRDF publishes consumptions per reading period (published data: from one
meter reading to the next, 6 months for a 6M meter) or per gas day
(informative data of the 1M and MM meters), never per calendar month.
``releves_to_mensuel`` turns them into the monthly ``ReleveAPI`` shape stored
in ``consommation_pdl``.

The rule is IPPER's own (validated by the business, IS-2053), it comes from
no GRDF document. For each calendar month, the first that applies:

1. a ``Définitive`` published block covering exactly the month: its energy;
2. informative data on every day of the month: their sum;
3. published blocks covering every day of the month: each block's energy is
   spread evenly over its days, the days of the month are summed.

A month missing a single day is not emitted: only complete months are
stored. The nature is ``B`` (measured) when every contributing row is
``Mesuré``, else ``E`` (estimated). Energies are GRDF's raw kWh (PCS).
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
import unicodedata

from app.enums.grdf_frequence_releve import GrdfFrequenceReleveEnum
from app.integrations.grdf.model import Consommation, ReleveConso
from app.services.consommation_pdl import ReleveAPI


NATURE_MESURE = "B"
NATURE_ESTIME = "E"

#: Frequencies for which GRDF serves informative (daily) data.
FREQUENCES_INFORMATIVES = frozenset(
    {
        GrdfFrequenceReleveEnum.mensuelle.code_grdf,
        GrdfFrequenceReleveEnum.mensuelle_telereleve.code_grdf,
    }
)

_QUALIF_MESURE = "mesure"
_QUALIF_ABSENCE = "absence de donnees"
_STATUT_DEFINITIVE = "definitive"


@dataclass(frozen=True)
class _Jour:
    """Energy attributed to one gas day and whether it was measured."""

    energie: float
    mesure: bool


def _fold(value: str | None) -> str:
    """Lower-case, accent-free form of a GRDF label."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value.strip().lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _usable(conso: Consommation | None) -> bool:
    """Whether a block carries an energy that can be attributed to days."""
    return (
        conso is not None
        and conso.energie is not None
        and _fold(conso.type_qualif_conso) != _QUALIF_ABSENCE
    )


def _bornes(conso: Consommation) -> tuple[date, date] | None:
    """Gas days ``[debut, fin)`` covered by a block, ``None`` when empty."""
    if conso.date_debut_consommation is None or conso.date_fin_consommation is None:
        return None
    debut = conso.date_debut_consommation.date()
    fin = conso.date_fin_consommation.date()
    return (debut, fin) if fin > debut else None


def _is_mesure(conso: Consommation) -> bool:
    return _fold(conso.type_qualif_conso) == _QUALIF_MESURE


def _is_definitive(conso: Consommation) -> bool:
    return _fold(conso.statut_conso) == _STATUT_DEFINITIVE


def _mois_suivant(premier: date) -> date:
    return (premier.replace(day=28) + timedelta(days=4)).replace(day=1)


def _jours_du_mois(premier: date) -> list[date]:
    return [
        premier.replace(day=day)
        for day in range(1, monthrange(premier.year, premier.month)[1] + 1)
    ]


def _blocs_publies(
    publiees: list[ReleveConso],
) -> list[tuple[date, date, Consommation]]:
    """Usable published blocks, provisional ones first so that a definitive
    block on the same days overrides them."""
    blocs = []
    for releve in publiees:
        conso = releve.consommation
        if not _usable(conso):
            continue
        bornes = _bornes(conso)
        if bornes is not None:
            blocs.append((*bornes, conso))
    return sorted(blocs, key=lambda bloc: (_is_definitive(bloc[2]), bloc[0], bloc[1]))


def _jours_publies(blocs: list[tuple[date, date, Consommation]]) -> dict[date, _Jour]:
    """Energy of each published block spread evenly over its gas days."""
    jours: dict[date, _Jour] = {}
    for debut, fin, conso in blocs:
        nb_jours = (fin - debut).days
        jour = _Jour(energie=conso.energie / nb_jours, mesure=_is_mesure(conso))
        for offset in range(nb_jours):
            jours[debut + timedelta(days=offset)] = jour
    return jours


def _jours_informatifs(informatives: list[ReleveConso]) -> dict[date, _Jour]:
    """Informative energy per gas day (a definitive row overrides a
    provisional one on the same day)."""
    rows = []
    for releve in informatives:
        conso = releve.consommation
        if not _usable(conso):
            continue
        bornes = _bornes(conso)
        jour = conso.journee_gaziere or (bornes[0] if bornes else None)
        if jour is not None:
            rows.append((jour, conso))
    jours: dict[date, _Jour] = {}
    for jour, conso in sorted(rows, key=lambda row: (_is_definitive(row[1]), row[0])):
        jours[jour] = _Jour(energie=conso.energie, mesure=_is_mesure(conso))
    return jours


def _somme(jours: dict[date, _Jour], premier: date) -> ReleveAPI | None:
    """Monthly reading from a per-day map, ``None`` unless every day of the
    month is covered."""
    valeurs = [jours.get(jour) for jour in _jours_du_mois(premier)]
    if any(valeur is None for valeur in valeurs):
        return None
    return ReleveAPI(
        annee=premier.year,
        mois=premier.month,
        valeur=sum(valeur.energie for valeur in valeurs),
        nature=(
            NATURE_MESURE if all(valeur.mesure for valeur in valeurs) else NATURE_ESTIME
        ),
    )


def releves_to_mensuel(
    informatives: list[ReleveConso],
    publiees: list[ReleveConso],
    frequence: str | None = None,
) -> list[ReleveAPI]:
    """Complete calendar months covered by the GRDF streams of one PCE.

    ``frequence`` is the GRDF reading frequency code of the PCE (``6M``,
    ``1M``, ``MM``, ``JJ``): informative data are only considered for the
    frequencies GRDF serves them for (``1M``, ``MM``), or when the frequency
    is unknown. The result is sorted by month and deterministic: replaying
    the same streams yields the same readings.
    """
    blocs = _blocs_publies(publiees)
    jours_publies = _jours_publies(blocs)
    jours_informatifs = (
        _jours_informatifs(informatives)
        if frequence is None or frequence in FREQUENCES_INFORMATIVES
        else {}
    )

    exacts: dict[date, Consommation] = {
        debut: conso
        for debut, fin, conso in blocs
        if _is_definitive(conso) and debut.day == 1 and fin == _mois_suivant(debut)
    }

    mois = sorted(
        {jour.replace(day=1) for jour in (*jours_publies, *jours_informatifs)}
    )
    releves: list[ReleveAPI] = []
    for premier in mois:
        exact = exacts.get(premier)
        if exact is not None:
            releves.append(
                ReleveAPI(
                    annee=premier.year,
                    mois=premier.month,
                    valeur=float(exact.energie),
                    nature=NATURE_MESURE if _is_mesure(exact) else NATURE_ESTIME,
                )
            )
            continue
        releve = _somme(jours_informatifs, premier) or _somme(jours_publies, premier)
        if releve is not None:
            releves.append(releve)
    return releves
