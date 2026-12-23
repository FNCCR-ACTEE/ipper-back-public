"""Mock implementation of the Enedis SGE consulterMesuresDetailleesV3 operation.

Reads scenarios from the shared JSON fixture file (``mesures_pdls`` /
``mesures_default_scenario`` sections) and builds real lxml SOAP envelopes
fed through the production parser, so mock output can never drift from the
production path.

Activated by ``ENEDIS_SGE_MOCK_ENABLED=true`` in the environment.
"""

from datetime import date, time, timedelta
import hashlib
import logging
from typing import Any

from lxml import etree

from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.integrations.enedis.client import _RESPONSE_ENVELOPE
from app.integrations.enedis.index_service import LectureIndex, _parse_index_envelope
from app.integrations.enedis.mesures_service import (
    MesureMensuelle,
    _add_months,
    _aggregate_mensuel,
    _parse_envelope,
    _raise_for_sge_code,
)
from app.integrations.enedis.mock.mock_sge_service import _load_fixtures


logger = logging.getLogger(__name__)

_MESURES_NS = (
    "http://www.enedis.fr/sge/b2b/services/consultationmesuresdetaillees/common"
)
_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

_SUCCESS_CODE = "SGT200"

#: Days returned for a month listed in ``partial_month_indices``.
PARTIAL_MONTH_DAYS = 10

#: Days withheld at the end of a month listed in ``incomplete_month_indices``.
INCOMPLETE_MISSING_DAYS = 5


def _get_mesures_scenario(pdl_identifier: str) -> tuple[str, dict[str, Any]]:
    fixtures = _load_fixtures()
    suffix = pdl_identifier[-2:]
    pdl_config = fixtures.get("mesures_pdls", {}).get(suffix)
    if pdl_config is not None:
        return pdl_config["scenario"], pdl_config.get("data", {})
    default = fixtures.get("mesures_default_scenario", "success")
    return default, {}


# Seasonal weighting of the monthly total (heating-driven profile): winter
# months consume roughly 3x the summer ones, so dev charts look plausible.
_SEASONAL_FACTORS = {
    1: 1.6,
    2: 1.45,
    3: 1.25,
    4: 1.0,
    5: 0.8,
    6: 0.65,
    7: 0.55,
    8: 0.55,
    9: 0.75,
    10: 1.0,
    11: 1.3,
    12: 1.55,
}


def _pdl_factor(pdl_identifier: str) -> float:
    """Deterministic per-PDL scale in [0.7, 1.3] so PDLs get distinct curves.

    Derived from a stable digest — not ``hash()``, which varies with
    PYTHONHASHSEED across processes.
    """
    digest = hashlib.sha256(pdl_identifier.encode()).hexdigest()
    return 0.7 + (int(digest[:8], 16) % 61) / 100


def _generate_days(
    pdl_identifier: str, date_debut: date, date_fin: date, data: dict[str, Any]
) -> list[dict[str, str]]:
    """One point per day in ``[date_debut, date_fin)``, mirroring production
    (daily ENERGIE points, ``d`` = the measured day).

    Each month's daily values sum exactly to
    ``int(base_wh * seasonal_factor(month) * pdl_factor(pdl))`` Wh —
    deterministic, seasonal and distinct per PDL, while fixtures keep
    controlling the overall scale through ``base_wh``. Month indices count
    from the first month of the requested window (0-based) and select the
    fixture ``data`` knobs:

    - ``estimated_month_indices``: nature "E" (estimé) instead of "B"
      (réel) on every day of the month;
    - ``missing_month_indices``: no point at all for the month (meter gap →
      no consumption row);
    - ``partial_month_indices``: only the first ``PARTIAL_MONTH_DAYS`` days
      are returned (subscription move / termination mid-month) — the
      production aggregation then drops the month as incomplete, which is
      the path exercised;
    - ``incomplete_month_indices``: the last ``INCOMPLETE_MISSING_DAYS`` days
      are withheld (month in progress / points not yet received by Enedis),
      so the production aggregation drops and reports the month.
    """
    base_wh = int(data.get("base_wh", 350000))
    estimated = set(data.get("estimated_month_indices", []))
    missing = set(data.get("missing_month_indices", []))
    partial = set(data.get("partial_month_indices", []))
    incomplete = set(data.get("incomplete_month_indices", []))
    scale = _pdl_factor(pdl_identifier)
    days: list[dict[str, str]] = []
    start = date(date_debut.year, date_debut.month, 1)
    index = 0
    while start < date_fin:
        fin = _add_months(start, 1)
        month_wh = int(base_wh * _SEASONAL_FACTORS[start.month] * scale)
        nb_days = (fin - start).days
        quotient, reste = divmod(month_wh, nb_days)
        nature = "E" if index in estimated else "B"
        if index in missing:
            emitted_days = 0
        elif index in partial:
            emitted_days = min(PARTIAL_MONTH_DAYS, nb_days)
        elif index in incomplete:
            emitted_days = nb_days - INCOMPLETE_MISSING_DAYS
        else:
            emitted_days = nb_days
        for offset in range(emitted_days):
            days.append(
                {
                    "v": str(quotient + 1 if offset < reste else quotient),
                    "d": (start + timedelta(days=offset)).isoformat(),
                    "n": nature,
                }
            )
        start = fin
        index += 1
    return days


def _build_mock_mesures_envelope(
    pdl_identifier: str,
    days: list[dict[str, str]],
    unite: str = "Wh",
) -> etree._Element:
    nsmap = {"soap": _SOAP_NS, "tech": _TECH_NS, "ns": _MESURES_NS}
    envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)

    header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
    acquittement = etree.SubElement(header, f"{{{_TECH_NS}}}acquittement")
    # Enedis sends ``resultat`` unprefixed (empty namespace); mirror that here
    # so the mock stays faithful to the real wire format.
    resultat = etree.SubElement(acquittement, "resultat")
    resultat.set("code", _SUCCESS_CODE)
    resultat.text = "Succès"

    body = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Body")
    # Only the response wrapper is namespaced; children are unprefixed.
    response_el = etree.SubElement(
        body, f"{{{_MESURES_NS}}}consulterMesuresDetailleesResponseV3"
    )
    etree.SubElement(response_el, "pointId").text = pdl_identifier
    etree.SubElement(response_el, "mesuresCorrigees").text = "BRUT"

    grandeur = etree.SubElement(response_el, "grandeur")
    etree.SubElement(grandeur, "grandeurMetier").text = "CONS"
    etree.SubElement(grandeur, "grandeurPhysique").text = "EA"
    etree.SubElement(grandeur, "unite").text = unite
    for day in days:
        # ``v``/``d``/``n`` are child elements on the real wire, not XML
        # attributes; production sends no step element for daily ENERGIE.
        point = etree.SubElement(grandeur, "points")
        etree.SubElement(point, "v").text = day["v"]
        etree.SubElement(point, "d").text = day["d"]
        etree.SubElement(point, "n").text = day["n"]

    return envelope


async def mock_consulter_mesures_mensuelles(
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str,
    corrigees: bool = False,
) -> list[MesureMensuelle]:
    scenario, data = _get_mesures_scenario(pdl_identifier)
    logger.info(
        "SGE mock consulter-mesures for PDL %s: scenario=%s, %s -> %s (%s, corrigees=%s)",
        pdl_identifier,
        scenario,
        date_debut,
        date_fin,
        cadre_acces,
        corrigees,
    )

    if scenario == "timeout":
        raise EnedisSgeTimeoutError()

    if scenario == "api_error":
        raise EnedisSgeApiError(data.get("error_detail", "Erreur mock SGE"))

    # Functional errors go through the production code mapping so the mock
    # can never drift from it.
    if scenario == "consent_refused":
        _raise_for_sge_code(
            "SGT4G2",
            "Consultation non autorisée sans accord client",
            pdl_identifier,
        )
    if scenario == "history_depth":
        _raise_for_sge_code(
            "SGT4L8", "Profondeur d'historique dépassée", pdl_identifier
        )
    if scenario == "point_inconnu":
        _raise_for_sge_code("SGT4F6", "Point inexistant", pdl_identifier)

    # ``partial_estime`` is a legacy alias of ``success``: partial only refers
    # to the estimated months, every month is still fully populated.
    if scenario in ("success", "partial_estime"):
        days = _generate_days(pdl_identifier, date_debut, date_fin, data)
        envelope = _build_mock_mesures_envelope(pdl_identifier, days)
        _RESPONSE_ENVELOPE.set(envelope)
        # Feed the mock envelope through the production parser and monthly
        # aggregation (kWh conversion, complete-month rule) — same parity
        # guarantee as the DTC mock.
        points = _parse_envelope(envelope, pdl_identifier)
        return _aggregate_mensuel({p.jour: p for p in points}, pdl_identifier)

    # C1-C4 meter: ENERGIE answers "no measure on this point" (or nothing),
    # the readings sync then falls back on ``mock_consulter_index_lectures``.
    if scenario == SCENARIO_INDEX_FALLBACK:
        behaviour = data.get("energie_behaviour", "SGT4G3")
        if behaviour == "empty":
            envelope = _build_mock_mesures_envelope(pdl_identifier, [])
            _RESPONSE_ENVELOPE.set(envelope)
            return _aggregate_mensuel({}, pdl_identifier)
        _raise_for_sge_code(
            behaviour, "Aucune mesure trouvée sur ce point.", pdl_identifier
        )

    raise EnedisSgeApiError(f"Scénario mock inconnu : {scenario}")


# ---------------------------------------------------------------------------
# INDEX branch (mesuresTypeCode=INDEX) — C1-C4 meters and the C5 totalizer.
# ---------------------------------------------------------------------------

#: ``mesures_pdls`` scenario whose ENERGIE is unavailable and whose INDEX
#: readings are generated from the ``index_profile`` fixture knob.
SCENARIO_INDEX_FALLBACK = "index_fallback"

#: Register value at the first requested day; the mock consumption of each
#: day is then accumulated on top of it (same daily values as ENERGIE, so an
#: INDEX-fed PDL yields exactly the ENERGIE months of a ``success`` PDL).
INDEX_BASE_WH = 1_000_000

# Calendrier Distributeur of the homologation C2-C4 trace: five classes whose
# indexes partition the total (shares in %, remainder on HPH).
_C4_CLASSES = (
    ("HPH", "Heures Pleines Hiver / Saison Haute", 30),
    ("P", "POINTE", 5),
    ("HCH", "Heures Creuses Hiver / Saison Haute", 25),
    ("HPE", "Heures Pleines Eté", 20),
    ("HCE", "Heures Creuses Eté", 20),
)
_CALENDRIER_LIBELLES = {
    "D": "Distributeur",
    "DI000001": "Sans différenciation temporelle",
    "FC000032": "Heures Pleines/Creuses",
}


def _split_index(total: int, classes) -> dict[str, int]:
    """Partition a cumulative index over classes by fixed shares."""
    parts = {classe: total * share // 100 for classe, _, share in classes[1:]}
    parts[classes[0][0]] = total - sum(parts.values())
    return parts


def _c4_readings(
    jour: date, total: int, contexte: str, type_releve: str, motif: str | None
) -> list[dict[str, Any]]:
    return [
        {
            "d": f"{jour.isoformat()} 01:00:00",
            "v": valeur,
            "iv": 0,
            "calendrier": "D",
            "classe": classe,
            "classe_libelle": libelle,
            "code_cadran": None,
            "contexte": contexte,
            "type": type_releve,
            "motif": motif,
            "totalisateur": False,
        }
        for (classe, libelle, _), valeur in zip(
            _C4_CLASSES, _split_index(total, _C4_CLASSES).values(), strict=True
        )
    ]


def _c5_readings(jour: date, total: int) -> list[dict[str, Any]]:
    """C5 shape of the homologation trace: BASE calendar, HP/HC calendar
    (alternative views of the same total) and the IDX_EAS_T totalizer."""
    d = f"{jour.isoformat()} 01:00:00"
    common = {"d": d, "iv": 0, "contexte": "COL", "type": "AQ", "motif": None}
    hp = total * 60 // 100
    return [
        {
            **common,
            "v": total,
            "calendrier": "DI000001",
            "classe": "BASE",
            "classe_libelle": "Base",
            "code_cadran": "IDX_EAS_D1",
            "totalisateur": False,
        },
        {
            **common,
            "v": hp,
            "calendrier": "FC000032",
            "classe": "HP",
            "classe_libelle": "Heures Pleines",
            "code_cadran": "IDX_EAS_F2",
            "totalisateur": False,
        },
        {
            **common,
            "v": total - hp,
            "calendrier": "FC000032",
            "classe": "HC",
            "classe_libelle": "Heures Creuses",
            "code_cadran": "IDX_EAS_F1",
            "totalisateur": False,
        },
        {
            **common,
            "v": total,
            "calendrier": None,
            "classe": None,
            "classe_libelle": None,
            "code_cadran": "IDX_EAS_T",
            "totalisateur": True,
        },
    ]


#: The mock register is continuous in time: its value on a given day never
#: depends on the requested window, so chunked syncs (newest-first, 12-month
#: calls) difference consistently across chunk boundaries.
INDEX_EPOCH = date(2020, 1, 1)


def _generate_index_readings(
    pdl_identifier: str, date_debut: date, date_fin: date, data: dict[str, Any]
) -> list[dict[str, Any]]:
    """Cumulative EA index readings over ``[date_debut, date_fin]``
    (inclusive: the reading dated ``date_fin`` closes the last month).

    The register starts at ``INDEX_BASE_WH`` on ``INDEX_EPOCH`` and
    accumulates the same daily consumption as the ENERGIE mock
    (``_generate_days`` with the fixture ``base_wh``), so an INDEX-fed PDL
    yields exactly the ENERGIE months of a ``success`` PDL. Fixture knobs:

    - ``index_profile``: ``daily_fmr`` (one C4 reading per day, contexte
      FMR/RC, calendrier D), ``monthly_rm`` (one C4 reading per month on
      ``reading_day``, FMR/RM — months are then prorated, nature E),
      ``totalisateur_c5`` (daily C5 readings with two calendars and the
      totalizer cadran);
    - ``reset_date`` (ISO date): meter change on that day, emitted as a CRI
      DEPOSE_FOURNISSEUR reading of the old register and a CRI
      POSE_FOURNISSEUR reading at 0; the new register accumulates from there.
    """
    profile = data.get("index_profile", "daily_fmr")
    reading_day = int(data.get("reading_day", 15))
    reset_day = (
        date.fromisoformat(data["reset_date"]) if data.get("reset_date") else None
    )

    conso_by_day = {
        date.fromisoformat(day["d"]): int(day["v"])
        for day in _generate_days(
            pdl_identifier,
            INDEX_EPOCH,
            date_fin + timedelta(days=1),
            {"base_wh": data.get("base_wh", 350000)},
        )
    }

    readings: list[dict[str, Any]] = []
    total = INDEX_BASE_WH
    jour = INDEX_EPOCH
    while jour <= date_fin:
        if jour == reset_day:
            if jour >= date_debut:
                readings.extend(
                    _c4_readings(jour, total, "CRI", "LC", "DEPOSE_FOURNISSEUR")
                )
            total = 0
            if jour >= date_debut:
                readings.extend(
                    _c4_readings(jour, total, "CRI", "LC", "POSE_FOURNISSEUR")
                )
        elif jour >= date_debut:
            if profile == "totalisateur_c5":
                readings.extend(_c5_readings(jour, total))
            elif profile == "monthly_rm":
                last_day = (_add_months(jour, 1) - timedelta(days=1)).day
                if jour.day == min(reading_day, last_day):
                    readings.extend(_c4_readings(jour, total, "FMR", "RM", None))
            else:
                readings.extend(_c4_readings(jour, total, "FMR", "RC", None))
        total += conso_by_day.get(jour, 0)
        jour += timedelta(days=1)
    return readings


def _build_mock_index_envelope(
    pdl_identifier: str, readings: list[dict[str, Any]], unite: str = "Wh"
) -> etree._Element:
    """Wire shape of the INDEX branch: ``contexte > grandeur > calendrier >
    classeTemporelle > valeur{d,v,iv}`` plus ``grandeur/cadranTotalisateur``."""
    envelope = _build_mock_mesures_envelope(pdl_identifier, [], unite)
    response_el = envelope.find(
        f".//{{{_MESURES_NS}}}consulterMesuresDetailleesResponseV3"
    )
    # An INDEX answer carries no top-level ``grandeur``.
    response_el.remove(response_el.find("grandeur"))

    by_contexte: dict[tuple, list[dict[str, Any]]] = {}
    for reading in readings:
        key = (reading["contexte"], reading["type"], reading["motif"])
        by_contexte.setdefault(key, []).append(reading)

    for (contexte, type_releve, motif), items in by_contexte.items():
        contexte_el = etree.SubElement(response_el, "contexte")
        etree.SubElement(contexte_el, "etapeMetier").text = "BRUT"
        etree.SubElement(contexte_el, "contexteReleve").text = contexte
        etree.SubElement(contexte_el, "typeReleve").text = type_releve
        if motif:
            etree.SubElement(contexte_el, "motifReleve").text = motif
        grandeur = etree.SubElement(contexte_el, "grandeur")
        etree.SubElement(grandeur, "grandeurMetier").text = "CONS"
        etree.SubElement(grandeur, "grandeurPhysique").text = "EA"
        etree.SubElement(grandeur, "unite").text = unite

        calendriers: dict[str, dict[str, list[dict[str, Any]]]] = {}
        totalisateur: list[dict[str, Any]] = []
        for reading in items:
            if reading["totalisateur"]:
                totalisateur.append(reading)
            else:
                calendriers.setdefault(reading["calendrier"], {}).setdefault(
                    reading["classe"], []
                ).append(reading)

        for id_calendrier, classes in calendriers.items():
            calendrier_el = etree.SubElement(grandeur, "calendrier")
            etree.SubElement(calendrier_el, "idCalendrier").text = id_calendrier
            etree.SubElement(
                calendrier_el, "libelleCalendrier"
            ).text = _CALENDRIER_LIBELLES.get(id_calendrier, id_calendrier)
            for id_classe, valeurs in classes.items():
                classe_el = etree.SubElement(calendrier_el, "classeTemporelle")
                etree.SubElement(classe_el, "idClasseTemporelle").text = id_classe
                etree.SubElement(classe_el, "libelleClasseTemporelle").text = (
                    valeurs[0]["classe_libelle"] or id_classe
                )
                if valeurs[0]["code_cadran"]:
                    etree.SubElement(classe_el, "codeCadran").text = valeurs[0][
                        "code_cadran"
                    ]
                for reading in valeurs:
                    _add_valeur(classe_el, reading)

        if totalisateur:
            total_el = etree.SubElement(grandeur, "cadranTotalisateur")
            etree.SubElement(total_el, "codeCadran").text = totalisateur[0][
                "code_cadran"
            ]
            for reading in totalisateur:
                _add_valeur(total_el, reading)

    return envelope


def _add_valeur(parent: etree._Element, reading: dict[str, Any]) -> None:
    valeur = etree.SubElement(parent, "valeur")
    etree.SubElement(valeur, "d").text = reading["d"]
    etree.SubElement(valeur, "v").text = str(reading["v"])
    etree.SubElement(valeur, "iv").text = str(reading["iv"])


async def mock_consulter_index_lectures(
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str,
) -> list[LectureIndex]:
    """Mock of ``consulter_index_lectures``: INDEX readings exist only for
    ``index_fallback`` PDLs (the mock Linky C5 points have none, mirroring
    a real sync that never needs them); error scenarios raise as ENERGIE."""
    scenario, data = _get_mesures_scenario(pdl_identifier)
    logger.info(
        "SGE mock consulter-index for PDL %s: scenario=%s, %s -> %s (%s)",
        pdl_identifier,
        scenario,
        date_debut,
        date_fin,
        cadre_acces,
    )
    if scenario == "timeout":
        raise EnedisSgeTimeoutError()
    if scenario == "api_error":
        raise EnedisSgeApiError(data.get("error_detail", "Erreur mock SGE"))
    if scenario != SCENARIO_INDEX_FALLBACK:
        return []

    readings = _generate_index_readings(pdl_identifier, date_debut, date_fin, data)
    envelope = _build_mock_index_envelope(pdl_identifier, readings)
    _RESPONSE_ENVELOPE.set(envelope)
    # Production parser, same parity guarantee as the ENERGIE mock.
    return sorted(
        _parse_index_envelope(envelope, pdl_identifier),
        key=lambda lecture: (
            lecture.jour,
            lecture.heure or time.min,
            lecture.calendrier,
            lecture.classe,
        ),
    )
