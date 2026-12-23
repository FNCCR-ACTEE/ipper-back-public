"""Enedis SGE INDEX readings fallback (ConsulterMesuresDetaillees v3, INDEX).

Production SGE serves daily ENERGIE points for ~C5 Linky meters only. C1-C4
meters (read by tele-access or regular measurement flows) answer « Aucune
mesure trouvée sur ce point » to ENERGIE, but expose *daily index readings*
on every segment (guide 0497 §2.2.2: 36 months, limited to the last mise en
service). This module reads those cumulative registers and rebuilds monthly
consumptions by differencing consecutive readings, spreading each reading
period over the calendar months it covers by daily share.

Wire facts (guide 0497 v1.5.0 §5.2.1.3 and homologation traces):

- same SOAP operation and endpoint as ENERGIE, ``mesuresTypeCode=INDEX``,
  never ``mesuresPas`` (blocking on C1-C4), ``mesuresCorrigees=false``;
- response branch ``contexte[]/grandeur[]/calendrier[]/classeTemporelle[]/
  valeur{d,v,iv}`` plus an optional ``grandeur/cadranTotalisateur`` (C5
  only); ``d`` is the reading date, the index dated ``d`` being the register
  state at the start of day ``d``; ``v`` is the cumulative index in
  ``unite``; ``iv`` is a 4-bit plausibility mask (0 = valid);
- several ``contexte`` blocks (FMR, RHF, CRD, CRI...) may cover the same
  day; ``motifReleve`` POSE/DEPOSE_FOURNISSEUR on a CRI reading marks a
  register change that must never be differenced across.

The transport reuses ``mesures_service._request_window`` so the fault and
functional-code mapping is shared with the ENERGIE path.
"""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time, timedelta
import logging

from app.core.settings import get_enedis_sge_settings
from app.enums.enedis_mesure_type import EnedisMesureTypeEnum
from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeMeasureUnavailableError,
)
from app.integrations.enedis.client import get_sge_mesures_client
from app.integrations.enedis.mesures_service import (
    _SOAP_NS,
    _WH_PER_KWH,
    MesureMensuelle,
    _add_months,
    _request_window,
    _split_windows,
)


logger = logging.getLogger(__name__)

#: Pseudo calendar id of the ``cadranTotalisateur`` readings (C5 only): the
#: meter's own cross-calendar total, preferred over any per-class series.
CALENDRIER_TOTALISATEUR = "TOTALISATEUR"

#: ``iv`` bits that invalidate a reading for differencing: 1 transmission
#: incoherence, 2 decreasing index, 4 consumption above the subscribed
#: power. Bit 8 (register evolution "not useful" for billing) is kept: the
#: value itself is trustworthy.
_IV_INVALID_MASK = 0b0111

#: Preference between several ``contexte`` readings of the same day: regular
#: flows first, on-site interventions last.
_CONTEXTE_PRIORITY = {"FMR": 0, "RHF": 1, "COL": 2, "CRD": 3, "CRI": 4}
_UNKNOWN_PRIORITY = 99

MOTIF_POSE = "POSE_FOURNISSEUR"
MOTIF_DEPOSE = "DEPOSE_FOURNISSEUR"


@dataclass(frozen=True)
class LectureIndex:
    """One index reading of one classe temporelle, normalized to Wh.

    ``jour`` is the date part of ``<d>`` (the register state at the start of
    that day); ``heure`` is only kept to tell apart several readings of the
    same day (meter change). ``calendrier``/``classe`` identify the series;
    ``CALENDRIER_TOTALISATEUR`` flags the C5 totalizer cadran.
    """

    jour: date
    heure: time | None
    valeur_wh: int
    iv: int
    calendrier: str
    classe: str
    contexte_releve: str | None
    type_releve: str | None
    motif_releve: str | None
    is_totalisateur: bool = False


@dataclass(frozen=True)
class _PointIndex:
    """One usable register total on the differencing timeline."""

    jour: date
    valeur_wh: int
    is_pose: bool = False
    is_depose: bool = False


def _parse_index_date(raw: str) -> tuple[date, time | None]:
    # ``<d>`` is local Europe/Paris, "YYYY-MM-DD" or "YYYY-MM-DD HH:MM:SS".
    jour = date.fromisoformat(raw[:10])
    if len(raw) < 19:
        return jour, None
    try:
        return jour, time.fromisoformat(raw[11:19])
    except ValueError:
        return jour, None


def _parse_index_envelope(envelope, pdl_identifier: str) -> list[LectureIndex]:
    """Extract every EA index reading of a consulterMesuresDetailleesV3 envelope.

    Reads the INDEX branch only (``contexte`` blocks); an answer without any
    ``contexte`` is a legitimate "no data" (empty list), not an error. Values
    are normalized to integer Wh; an unexpected unit raises rather than
    risking silently mis-scaled indexes.
    """
    response = envelope.find(
        f"{{{_SOAP_NS}}}Body//{{*}}consulterMesuresDetailleesResponseV3"
    )
    if response is None:
        raise EnedisSgeApiError(
            "Réponse SGE invalide : corps consulterMesuresDetailleesResponseV3 absent."
        )

    lectures: list[LectureIndex] = []

    def _append(valeur, *, calendrier: str, classe: str, totalisateur: bool, ctx):
        d_txt = valeur.findtext("{*}d")
        v_txt = valeur.findtext("{*}v")
        if not d_txt or not v_txt:
            logger.warning(
                "SGE index valeur ignorée pour le PDL %s : v=%r, d=%r",
                pdl_identifier,
                v_txt,
                d_txt,
            )
            return
        jour, heure = _parse_index_date(d_txt)
        iv_txt = valeur.findtext("{*}iv")
        try:
            iv = int(iv_txt) if iv_txt else 0
        except ValueError:
            iv = 0
        lectures.append(
            LectureIndex(
                jour=jour,
                heure=heure,
                valeur_wh=int(round(float(v_txt) * ctx["factor"])),
                iv=iv,
                calendrier=calendrier,
                classe=classe,
                contexte_releve=ctx["contexte_releve"],
                type_releve=ctx["type_releve"],
                motif_releve=ctx["motif_releve"],
                is_totalisateur=totalisateur,
            )
        )

    for contexte in response.findall("{*}contexte"):
        ctx = {
            "contexte_releve": contexte.findtext("{*}contexteReleve"),
            "type_releve": contexte.findtext("{*}typeReleve"),
            "motif_releve": contexte.findtext("{*}motifReleve"),
        }
        for grandeur in contexte.findall("{*}grandeur"):
            physique = grandeur.findtext("{*}grandeurPhysique")
            if physique not in (None, "EA"):
                continue
            unite = grandeur.findtext("{*}unite")
            if unite == "Wh":
                ctx["factor"] = 1
            elif unite == "kWh":
                ctx["factor"] = _WH_PER_KWH
            else:
                raise EnedisSgeApiError(
                    f"Unité inattendue dans la réponse SGE : {unite}"
                )

            for calendrier in grandeur.findall("{*}calendrier"):
                id_calendrier = calendrier.findtext("{*}idCalendrier") or ""
                for classe in calendrier.findall("{*}classeTemporelle"):
                    id_classe = (
                        classe.findtext("{*}idClasseTemporelle")
                        or classe.findtext("{*}codeCadran")
                        or ""
                    )
                    for valeur in classe.findall("{*}valeur"):
                        _append(
                            valeur,
                            calendrier=id_calendrier,
                            classe=id_classe,
                            totalisateur=False,
                            ctx=ctx,
                        )

            totalisateur = grandeur.find("{*}cadranTotalisateur")
            if totalisateur is not None:
                code_cadran = totalisateur.findtext("{*}codeCadran") or ""
                for valeur in totalisateur.findall("{*}valeur"):
                    _append(
                        valeur,
                        calendrier=CALENDRIER_TOTALISATEUR,
                        classe=code_cadran,
                        totalisateur=True,
                        ctx=ctx,
                    )

    return lectures


def _select_series(
    lectures: list[LectureIndex],
) -> tuple[list[LectureIndex], set[str]]:
    """Pick the one series that represents the point's energy.

    Calendars are alternative views of the same energy (a C5 point returns
    both a BASE calendar and an HP/HC one): summing across calendars would
    double count. The totalizer cadran, when present, is the meter's own
    total; otherwise the calendar with the widest day coverage is kept
    (deterministic tie-break on the id) together with its set of classes.
    """
    totalisateur = [lecture for lecture in lectures if lecture.is_totalisateur]
    if totalisateur:
        counts: dict[str, int] = defaultdict(int)
        for lecture in totalisateur:
            counts[lecture.classe] += 1
        classe = max(sorted(counts), key=counts.__getitem__)
        return [lecture for lecture in totalisateur if lecture.classe == classe], {
            classe
        }

    days_by_calendrier: dict[str, set[date]] = defaultdict(set)
    for lecture in lectures:
        days_by_calendrier[lecture.calendrier].add(lecture.jour)
    if not days_by_calendrier:
        return [], set()
    calendrier = min(
        days_by_calendrier, key=lambda cal: (-len(days_by_calendrier[cal]), cal)
    )
    series = [lecture for lecture in lectures if lecture.calendrier == calendrier]
    return series, {lecture.classe for lecture in series}


def _daily_points(
    series: list[LectureIndex], classes: set[str], pdl_identifier: str
) -> list[_PointIndex]:
    """Collapse the series into at most two register totals per day.

    Readings are grouped per physical reading ``(jour, heure, contexte,
    motif)``; a group missing one of the series' classes would understate
    the total and is ignored. Per day, a DEPOSE reading (last state of the
    replaced register) becomes a closing point, and the POSE reading of the
    new register the opening point. Without any meter change, the
    best-ranked contexte is the day's point; on a DEPOSE without a usable
    POSE, the other readings of the day still belong to the replaced
    register and must not open an interval toward the new one.
    """
    groups: dict[tuple, dict[str, int]] = defaultdict(dict)
    for lecture in series:
        key = (
            lecture.jour,
            lecture.heure or time.min,
            lecture.contexte_releve,
            lecture.motif_releve,
        )
        groups[key].setdefault(lecture.classe, lecture.valeur_wh)

    by_day: dict[date, list[tuple[tuple, int]]] = defaultdict(list)
    for key, values in groups.items():
        if set(values) < classes:
            logger.info(
                "SGE index : relevé incomplet ignoré pour le PDL %s le %s "
                "(classes %s/%s)",
                pdl_identifier,
                key[0],
                len(values),
                len(classes),
            )
            continue
        by_day[key[0]].append((key, sum(values.values())))

    def _rank(item: tuple[tuple, int]) -> tuple[int, time]:
        (_, heure, contexte, _), _ = item
        return _CONTEXTE_PRIORITY.get(contexte or "", _UNKNOWN_PRIORITY), heure

    points: list[_PointIndex] = []
    for jour in sorted(by_day):
        readings = by_day[jour]
        deposes = [item for item in readings if item[0][3] == MOTIF_DEPOSE]
        poses = [item for item in readings if item[0][3] == MOTIF_POSE]
        others = [
            item for item in readings if item not in deposes and item not in poses
        ]
        if deposes:
            points.append(_PointIndex(jour, min(deposes, key=_rank)[1], is_depose=True))
        if poses:
            points.append(_PointIndex(jour, min(poses, key=_rank)[1], is_pose=True))
        elif others and not deposes:
            points.append(_PointIndex(jour, min(others, key=_rank)[1]))
    return points


def index_vers_mesures_mensuelles(
    lectures: list[LectureIndex],
    date_debut: date,
    date_fin: date,
    pdl_identifier: str,
) -> list[MesureMensuelle]:
    """Rebuild complete calendar months of consumption from index readings.

    Each valid interval between two consecutive register totals carries the
    consumption ``delta = fin - debut`` over ``[debut.jour, fin.jour)``,
    spread over the calendar months it overlaps by daily share. A month is
    emitted only when every one of its days is covered by valid intervals
    (a gap would understate it) and it lies in ``[date_debut, date_fin)``.
    Its nature is "B" when every interval touching it is bounded inside the
    month (daily or month-aligned readings: exact value) and "E" as soon as
    a share had to be estimated across a month boundary.

    Intervals are invalid — and leave their days uncovered — across a meter
    change (POSE/DEPOSE), on a decreasing index, or when a bound carries an
    ``iv`` plausibility flag. Readings taken during the day are treated as
    the state at the start of that day: an error bounded by one day of
    consumption, only on readings that are estimated anyway.
    """
    valides = [lecture for lecture in lectures if not lecture.iv & _IV_INVALID_MASK]
    if len(valides) < len(lectures):
        logger.info(
            "SGE index : %s relevé(s) écarté(s) pour vraisemblance (iv) sur le PDL %s",
            len(lectures) - len(valides),
            pdl_identifier,
        )

    series, classes = _select_series(valides)
    points = _daily_points(series, classes, pdl_identifier)

    wh: dict[date, float] = defaultdict(float)
    couverts: dict[date, int] = defaultdict(int)
    estime: dict[date, bool] = defaultdict(bool)

    for a, b in zip(points, points[1:], strict=False):
        if b.jour == a.jour:
            continue  # DEPOSE -> POSE gap on the day of a meter change
        if b.is_pose or a.is_depose or b.valeur_wh < a.valeur_wh:
            logger.warning(
                "SGE index : intervalle %s..%s ignoré pour le PDL %s "
                "(changement de compteur ou index décroissant)",
                a.jour,
                b.jour,
                pdl_identifier,
            )
            continue
        delta = b.valeur_wh - a.valeur_wh
        n = (b.jour - a.jour).days
        mois_debut = a.jour.replace(day=1)
        while mois_debut < b.jour:
            mois_fin = _add_months(mois_debut, 1)
            k = (min(b.jour, mois_fin) - max(a.jour, mois_debut)).days
            wh[mois_debut] += delta * k / n
            couverts[mois_debut] += k
            estime[mois_debut] |= a.jour < mois_debut or b.jour > mois_fin
            mois_debut = mois_fin

    mesures: list[MesureMensuelle] = []
    mois_debut = date_debut.replace(day=1)
    while mois_debut < date_fin:
        mois_fin = _add_months(mois_debut, 1)
        attendus = monthrange(mois_debut.year, mois_debut.month)[1]
        if couverts.get(mois_debut, 0) < attendus:
            logger.info(
                "SGE index : mois incomplet ignoré pour le PDL %s : %04d-%02d "
                "(%s/%s jours)",
                pdl_identifier,
                mois_debut.year,
                mois_debut.month,
                couverts.get(mois_debut, 0),
                attendus,
            )
        else:
            mesures.append(
                MesureMensuelle(
                    annee=mois_debut.year,
                    mois=mois_debut.month,
                    valeur_kwh=round(wh[mois_debut] / _WH_PER_KWH, 3),
                    unite="kWh",
                    nature="E" if estime[mois_debut] else "B",
                    date_debut=mois_debut,
                    date_fin=mois_fin,
                    source=EnedisMesureTypeEnum.index.value,
                )
            )
        mois_debut = mois_fin
    return mesures


def _index_windows(date_debut: date, date_fin: date) -> list[tuple[date, date]]:
    """``_split_windows`` whose trailing window, when shorter than a month,
    is merged into the previous one.

    The request runs one day past the caller's range: a 12-month chunk would
    otherwise cost a second call over a single day, which SGE answers with
    "no measure" (SGT4G3) whenever the meter was not read that very day.
    """
    windows = _split_windows(date_debut, date_fin)
    if len(windows) > 1 and _add_months(windows[-1][0], 1) > windows[-1][1]:
        windows[-2:] = [(windows[-2][0], windows[-1][1])]
    return windows


async def consulter_index_lectures(
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str = "ACCORD_CLIENT",
    *,
    today: date | None = None,
) -> list[LectureIndex]:
    """Fetch the EA index readings (soutirage) of one PDL over a window.

    The index dated ``date_fin`` (register state at the start of that day)
    closes the last month, and the SGE ``dateFin`` is exclusive: the request
    therefore extends one day past ``date_fin``, capped at today. Long
    ranges are split into several SGE calls (about 12 months each, well
    below the 3-year cap of SGT409) and merged; ``mesuresCorrigees`` is
    always ``false`` (no correction pipeline outside COURBE). Readings are
    returned sorted; SGE functional errors raise the matching ``BaseError``
    subclass and abort the whole call, except "no measure of this type"
    (``EnedisSgeMeasureUnavailableError``): a window answering it counts as
    empty (point commissioned inside the range) and the error is raised
    only when every window answered it.
    """
    if date_debut >= date_fin:
        raise EnedisSgeInvalidPeriodError(
            f"la date de début ({date_debut}) doit être antérieure à la date "
            f"de fin ({date_fin})."
        )

    settings = get_enedis_sge_settings()
    if settings.mock_enabled:
        from app.integrations.enedis.mock.mock_mesures_service import (
            mock_consulter_index_lectures,
        )

        return await mock_consulter_index_lectures(
            pdl_identifier, date_debut, date_fin, cadre_acces
        )

    today = today or date.today()
    fin_demandee = min(date_fin + timedelta(days=1), today)
    if fin_demandee <= date_debut:
        return []

    client = await get_sge_mesures_client()
    lectures: dict[tuple, LectureIndex] = {}
    windows = _index_windows(date_debut, fin_demandee)
    unavailable: list[EnedisSgeMeasureUnavailableError] = []
    for start, end in windows:
        try:
            envelope = await _request_window(
                client,
                settings,
                pdl_identifier,
                start,
                end,
                cadre_acces,
                False,
                mesures_type_code="INDEX",
            )
        except EnedisSgeMeasureUnavailableError as exc:
            logger.info(
                "SGE index : aucune mesure pour le PDL %s sur %s..%s (%s)",
                pdl_identifier,
                start,
                end,
                exc.code,
            )
            unavailable.append(exc)
            continue
        for lecture in _parse_index_envelope(envelope, pdl_identifier):
            key = (
                lecture.jour,
                lecture.heure,
                lecture.calendrier,
                lecture.classe,
                lecture.contexte_releve,
                lecture.motif_releve,
            )
            lectures.setdefault(key, lecture)

    if unavailable and len(unavailable) == len(windows):
        raise unavailable[-1]

    return sorted(
        lectures.values(),
        key=lambda lecture: (
            lecture.jour,
            lecture.heure or time.min,
            lecture.calendrier,
            lecture.classe,
        ),
    )


async def consulter_index_mensuels(
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str = "ACCORD_CLIENT",
) -> list[MesureMensuelle]:
    """Monthly consumptions of one PDL rebuilt from its index readings
    (``consulter_index_lectures`` + ``index_vers_mesures_mensuelles``)."""
    lectures = await consulter_index_lectures(
        pdl_identifier, date_debut, date_fin, cadre_acces
    )
    return index_vers_mesures_mensuelles(lectures, date_debut, date_fin, pdl_identifier)
