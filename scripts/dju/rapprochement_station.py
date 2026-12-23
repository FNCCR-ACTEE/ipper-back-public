"""Reconcile the annexe III weather stations with the Météo-France open data and compute
their degree-days.

Analysis script behind ``docs/dju-ajustement-climatique.md`` (§ 4.1, § 8.1 and § 10).
It is not wired into the application: it documents how ``stations_meteo_annexe3.xlsx``
(next to this script) was produced and is the starting point of the loading job
described in § 8.1.

Steps (all from the public data.gouv dataset, no credential):

1. list the dataset resources and keep the ``RR-T-Vent`` files, discovered by the
   ``latest-`` / ``previous-`` pattern (the years in the names roll every year);
2. stream every ``latest`` and ``previous`` file, index the active stations and keep the
   daily (Tmin, Tmax) of the wanted stations since 2001;
3. compute the daily degree-days with the OPERAT method (annexe III) and sum them by
   month;
4. derive the 2001-2020 monthly normal (complete years only) and the monthly actual
   values from 2021 to the last published day;
5. write the workbook: sheet ``stations`` (one row per input line, reconciliation status
   and the flags the frontend will need), sheet ``dju_normale`` (station × month),
   sheet ``dju_mensuel`` (station × year × month) and sheet ``colonnes`` (legend).

Input: a ``;`` separated CSV with the annexe III columns ``numero;station;departement;
altitude;lat;lon;zone;com_part`` plus three optional columns: ``origine``
(``annexe_iii`` by default, ``repli`` for a fallback station added by hand),
``remplacee_par`` (number of the fallback station of a closed or unknown post) and
``commentaire`` (free text carried over).

Usage::

    uv run --with requests python rapprochement_station.py annexe3_input.csv

The workbook goes to ``app/db/data/dju`` by default (second argument to override) and is
loaded in IPPER by ``make load-dju``.

Runtime: about ten minutes, bounded by the ~1 GB of ``previous`` files that are streamed
(nothing is kept on disk but the filtered rows).
"""

from __future__ import annotations

import calendar
import collections
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import io
import re
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.utils.dju import degree_days  # noqa: E402

import httpx
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter


DATASET_URL = "https://www.data.gouv.fr/api/1/datasets/donnees-climatologiques-de-base-quotidiennes/"
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parents[2] / "app" / "db" / "data" / "dju" / "stations_meteo_annexe3.xlsx"
)
NORMAL_YEARS = range(2001, 2021)
NORMAL_PERIOD = "2001-2020"
FIRST_ACTUAL_YEAR = 2021
COMPLETE_YEAR_MIN_DAYS = 360
NORMAL_PARTIAL_MIN_YEARS = 10
FIRST_DAY = "20010101"
DOWNLOAD_ATTEMPTS = 3
VERSION_ARRETE = (
    "annexe III, tableau remplacé par l'arrêté du 2025-08-01 (NOR ATDL2430864A)"
)

STATION_COLUMNS: dict[str, str] = {
    "numero_poste": "NUM_POSTE Météo-France sur 8 chiffres (code INSEE de la commune + ordre)",
    "origine": "annexe_iii : ligne de l'annexe ; repli : poste ajouté à la main pour remplacer un poste fermé ou inconnu",
    "departement": "département de l'annexe (01..95, 2A, 2B, 971..976)",
    "nom_annexe": "nom tel qu'écrit dans l'annexe (nom Météo-France pour un repli)",
    "zone_climatique": "colonne Zclim de l'annexe : H1a..H3 ou nom du DROM",
    "com_part": "colonne « Com Part » de l'annexe : partie du département couverte (vide = station par défaut)",
    "altitude_annexe": "altitude (m) de l'annexe",
    "nom_meteo_france": "NOM_USUEL dans les fichiers Météo-France",
    "altitude_meteo_france": "ALTI (m) Météo-France, valeur de référence",
    "lat_meteo_france": "LAT Météo-France (WGS84)",
    "lon_meteo_france": "LON Météo-France (WGS84)",
    "statut_poste": "active : présent dans latest ; ferme : présent dans previous seulement ; introuvable : absent des deux",
    "derniere_mesure": "dernier jour présent (AAAAMMJJ)",
    "station_remplacee": "VRAI si ce poste ne sert pas au calcul des réels et renvoie vers remplacee_par (flag à afficher)",
    "remplacee_par": "numero_poste du poste de repli, vide sinon",
    "annees_completes_2001_2020": "années de la période de référence ayant au moins 360 jours avec Tmin et Tmax",
    "annees_incompletes": "détail annee:nb_jours des années sous ce seuil",
    "statut_normale": "complete : 20 années ; partielle : 10 à 19 ; insuffisante : moins de 10, pas de normale (flag à afficher)",
    "djch_normale_annuelle": "somme des 12 normales mensuelles de DJ chauffage (feuille dju_normale)",
    "djfr_normale_annuelle": "idem refroidissement",
    "djch_2021": "DJ chauffage réels 2021, pour contrôle (feuille dju_mensuel)",
    "djch_2022": "DJ chauffage réels 2022",
    "djch_2023": "DJ chauffage réels 2023",
    "djch_2024": "DJ chauffage réels 2024",
    "version_arrete": "version de l'annexe III dont la ligne découle",
    "commentaire": "anomalies relevées et décisions",
}

NORMAL_COLUMNS: dict[str, str] = {
    "numero_poste": "station (feuille stations)",
    "mois": "1 à 12",
    "djch": "normale de DJ chauffage du mois : moyenne sur les années complètes de 2001-2020",
    "djfr": "normale de DJ refroidissement du mois",
    "nb_annees": "années complètes utilisées pour cette moyenne",
    "periode_reference": "2001-2020, figée (pas de recalcul sans décision explicite)",
}

MONTHLY_COLUMNS: dict[str, str] = {
    "numero_poste": "station (feuille stations)",
    "annee": "année civile",
    "mois": "1 à 12",
    "djch": "DJ chauffage réels du mois (somme des jours avec Tmin et Tmax)",
    "djfr": "DJ refroidissement réels du mois",
    "nb_jours": "jours du mois avec Tmin et Tmax",
    "jours_du_mois": "jours du calendrier",
    "complet": "VRAI si nb_jours = jours_du_mois ; un mois incomplet n'entre pas dans un ajustement annuel",
    "source_fichier": "previous-… (fichier historique, mensuel) ou latest-… (fichier courant, quotidien, valeurs provisoires)",
}


def file_codes(number: str) -> set[str]:
    """Code of the file that holds a station: Corsica is a single ``Q_20`` file, the overseas
    départements use three digits (Mayotte is ``985``)."""
    if number.startswith(("97", "98")):
        return {number[:3]}
    return {number[:2]}


def list_files(wanted: set[str]) -> tuple[list[str], list[str]]:
    """Return the (latest, previous) RR-T-Vent file URLs of the départements of the wanted stations."""
    codes = set().union(*(file_codes(number) for number in wanted))
    resources = httpx.get(DATASET_URL, timeout=60, follow_redirects=True).json()[
        "resources"
    ]
    urls = [
        r["url"]
        for r in resources
        if r["url"].endswith("_RR-T-Vent.csv.gz")
        and re.search(r"/Q_([0-9AB]+)_", r["url"])
        and re.search(r"/Q_([0-9AB]+)_", r["url"]).group(1) in codes
    ]
    return (
        [u for u in urls if "latest-" in u],
        [u for u in urls if "previous-" in u],
    )


def source_label(url: str) -> str:
    """``previous-1950-2024`` or ``latest-2025-2026`` from a file URL."""
    match = re.search(r"(previous|latest)-\d{4}-\d{4}", url)
    return match.group(0) if match else url


class _ChunkReader(io.RawIOBase):
    """File-like view over the raw byte chunks of a streamed httpx response."""

    def __init__(self, chunks):
        self._chunks = chunks
        self._pending = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while not self._pending:
            try:
                self._pending = next(self._chunks)
            except StopIteration:
                return 0
        size = min(len(buffer), len(self._pending))
        buffer[:size] = self._pending[:size]
        self._pending = self._pending[size:]
        return size


def read_rows(url: str):
    """Stream one gzipped Météo-France file and yield its rows as dicts."""
    with httpx.stream("GET", url, timeout=120, follow_redirects=True) as response:
        response.raise_for_status()
        raw = io.BufferedReader(_ChunkReader(response.iter_raw()))
        with gzip.open(raw, "rt", encoding="utf-8") as handle:
            yield from csv.DictReader(handle, delimiter=";")


def with_retries(function, url: str, *args):
    """Run ``function(url, *args)`` again on a network error: the S3 streams stall now and then."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            return function(url, *args)
        except httpx.HTTPError as error:
            if attempt == DOWNLOAD_ATTEMPTS:
                raise
            print(f"retry {attempt} for {url}: {error}", file=sys.stderr)
    return None


def scan_file(
    url: str, wanted: set[str], index_all: bool
) -> tuple[dict[str, dict], dict[str, dict[str, tuple[float, float]]]]:
    """Keep the daily (TN, TX) of the wanted stations since 2001, and index the stations.

    ``index_all`` indexes every station of the file (the small ``latest`` files, to know
    which posts are alive); the large ``previous`` files only index the wanted stations.
    """
    stations: dict[str, dict] = {}
    daily: dict[str, dict[str, tuple[float, float]]] = collections.defaultdict(dict)
    for row in read_rows(url):
        number = row["NUM_POSTE"]
        is_wanted = number in wanted
        if index_all or is_wanted:
            station = stations.get(number)
            if station is None:
                station = stations[number] = {
                    "nom": row["NOM_USUEL"],
                    "alti": row["ALTI"],
                    "lat": row["LAT"],
                    "lon": row["LON"],
                    "max": row["AAAAMMJJ"],
                }
            elif row["AAAAMMJJ"] > station["max"]:
                station["max"] = row["AAAAMMJJ"]
        if is_wanted and row["AAAAMMJJ"] >= FIRST_DAY and row["TN"] and row["TX"]:
            daily[number][row["AAAAMMJJ"]] = (float(row["TN"]), float(row["TX"]))
    print(f"scanned {url.rsplit('/', 1)[-1]}", file=sys.stderr)
    return stations, daily


def monthly_degree_days(daily: dict[str, tuple[float, float]]) -> dict[str, list]:
    """Sum the daily degree-days by ``YYYYMM``: [heating, cooling, days]."""
    monthly: dict[str, list] = collections.defaultdict(lambda: [0.0, 0.0, 0])
    for day, (tn, tx) in daily.items():
        heating, cooling = degree_days(tn, tx)
        bucket = monthly[day[:6]]
        bucket[0] += heating
        bucket[1] += cooling
        bucket[2] += 1
    return monthly


def complete_years(
    days: dict[str, tuple[float, float]],
) -> tuple[list[int], dict[int, int]]:
    """Years of the reference period with at least ``COMPLETE_YEAR_MIN_DAYS`` measured days."""
    per_year = {y: sum(1 for d in days if d.startswith(str(y))) for y in NORMAL_YEARS}
    return [y for y, n in per_year.items() if n >= COMPLETE_YEAR_MIN_DAYS], per_year


def normal_rows(number: str, monthly: dict[str, list], years: list[int]) -> list[dict]:
    """The 12 monthly normals of one station, on its complete years only."""
    rows = []
    for month in range(1, 13):
        values = [
            monthly[f"{y}{month:02d}"] for y in years if f"{y}{month:02d}" in monthly
        ]
        if not values:
            continue
        rows.append(
            {
                "numero_poste": number,
                "mois": month,
                "djch": round(statistics.mean(v[0] for v in values), 1),
                "djfr": round(statistics.mean(v[1] for v in values), 1),
                "nb_annees": len(values),
                "periode_reference": NORMAL_PERIOD,
            }
        )
    return rows


def monthly_rows(
    number: str, monthly: dict[str, list], sources: dict[str, str]
) -> list[dict]:
    """The actual monthly degree-days of one station from ``FIRST_ACTUAL_YEAR`` on."""
    rows = []
    for key in sorted(monthly):
        year, month = int(key[:4]), int(key[4:])
        if year < FIRST_ACTUAL_YEAR:
            continue
        heating, cooling, days = monthly[key]
        days_in_month = calendar.monthrange(year, month)[1]
        rows.append(
            {
                "numero_poste": number,
                "annee": year,
                "mois": month,
                "djch": round(heating, 1),
                "djfr": round(cooling, 1),
                "nb_jours": days,
                "jours_du_mois": days_in_month,
                "complet": days == days_in_month,
                "source_fichier": sources.get(key, ""),
            }
        )
    return rows


def station_record(
    row: dict[str, str],
    active: dict | None,
    days: dict[str, tuple[float, float]],
    monthly: dict[str, list],
    normals: list[dict],
    years: list[int],
    per_year: dict[int, int],
) -> dict:
    """One row of the ``stations`` sheet."""
    number = row["numero"].zfill(8)
    if len(years) == len(NORMAL_YEARS):
        statut_normale = "complete"
    elif len(years) >= NORMAL_PARTIAL_MIN_YEARS:
        statut_normale = "partielle"
    else:
        statut_normale = "insuffisante"
    replaced_by = (
        row.get("remplacee_par", "").zfill(8) if row.get("remplacee_par") else ""
    )
    record = {
        "numero_poste": number,
        "origine": row.get("origine") or "annexe_iii",
        "departement": row["departement"],
        "nom_annexe": row["station"],
        "zone_climatique": row["zone"],
        "com_part": row["com_part"],
        "altitude_annexe": int(row["altitude"]) if row["altitude"] else None,
        "nom_meteo_france": (active or {}).get("nom", ""),
        "altitude_meteo_france": int(active["alti"]) if active else None,
        "lat_meteo_france": float(active["lat"]) if active else None,
        "lon_meteo_france": float(active["lon"]) if active else None,
        "statut_poste": "active" if active else ("ferme" if days else "introuvable"),
        "derniere_mesure": (active or {}).get("max") or (max(days) if days else ""),
        "station_remplacee": bool(replaced_by),
        "remplacee_par": replaced_by,
        "annees_completes_2001_2020": len(years),
        "annees_incompletes": " ".join(
            f"{y}:{n}" for y, n in per_year.items() if n < COMPLETE_YEAR_MIN_DAYS
        ),
        "statut_normale": statut_normale,
        "djch_normale_annuelle": round(sum(n["djch"] for n in normals))
        if normals
        else None,
        "djfr_normale_annuelle": round(sum(n["djfr"] for n in normals))
        if normals
        else None,
    }
    for year in range(FIRST_ACTUAL_YEAR, 2025):
        record[f"djch_{year}"] = round(
            sum(monthly[f"{year}{m:02d}"][0] for m in range(1, 13))
        )
    record["version_arrete"] = VERSION_ARRETE
    record["commentaire"] = row.get("commentaire", "")
    return record


def add_sheet(
    workbook: Workbook, title: str, columns: dict[str, str], rows: list[dict]
) -> None:
    """Append a sheet with a bold frozen header, filters and fitted column widths."""
    sheet = workbook.create_sheet(title)
    sheet.append(list(columns))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([row[column] for column in columns])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, column in enumerate(columns, start=1):
        width = max([len(column)] + [len(str(r[column] or "")) for r in rows[:2000]])
        sheet.column_dimensions[get_column_letter(index)].width = min(width + 2, 60)


def write_workbook(
    stations: list[dict], normals: list[dict], monthly: list[dict], path: str
) -> None:
    """Write the four sheets of the reference workbook."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    add_sheet(workbook, "stations", STATION_COLUMNS, stations)
    add_sheet(workbook, "dju_normale", NORMAL_COLUMNS, normals)
    add_sheet(workbook, "dju_mensuel", MONTHLY_COLUMNS, monthly)
    legend = [
        {"feuille": sheet, "colonne": column, "signification": meaning}
        for sheet, columns in (
            ("stations", STATION_COLUMNS),
            ("dju_normale", NORMAL_COLUMNS),
            ("dju_mensuel", MONTHLY_COLUMNS),
        )
        for column, meaning in columns.items()
    ]
    add_sheet(
        workbook,
        "colonnes",
        {"feuille": "", "colonne": "", "signification": ""},
        legend,
    )
    workbook["colonnes"].column_dimensions["C"].width = 110
    workbook.save(path)


def main(input_path: str, output_path: str = str(DEFAULT_OUTPUT)) -> None:
    with open(input_path, encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    wanted = {row["numero"].zfill(8) for row in rows}

    latest_urls, previous_urls = list_files(wanted)
    active: dict[str, dict] = {}
    daily: dict[str, dict[str, tuple[float, float]]] = collections.defaultdict(dict)
    sources: dict[str, dict[str, str]] = collections.defaultdict(dict)
    with ThreadPoolExecutor(max_workers=6) as pool:
        urls = previous_urls + latest_urls
        for url, (stations, days) in zip(
            urls,
            pool.map(
                lambda u: with_retries(scan_file, u, wanted, "latest-" in u), urls
            ),
        ):
            label = source_label(url)
            if label.startswith("latest"):
                active.update(stations)
            for number, values in days.items():
                daily[number].update(values)
                for day in values:
                    sources[number][day[:6]] = label

    # A station can serve several départements (Paris-Montsouris for 75 and 92, Orly for 91
    # and 94): the ``stations`` sheet keeps one row per annexe line, the two degree-day sheets
    # one row per station.
    station_rows, normal_sheet, monthly_sheet = [], {}, {}
    for row in rows:
        number = row["numero"].zfill(8)
        days = daily.get(number, {})
        monthly = monthly_degree_days(days)
        years, per_year = complete_years(days)
        normals = (
            normal_rows(number, monthly, years)
            if len(years) >= NORMAL_PARTIAL_MIN_YEARS
            else []
        )
        normal_sheet.update({(number, n["mois"]): n for n in normals})
        for actual in monthly_rows(number, monthly, sources.get(number, {})):
            monthly_sheet[(number, actual["annee"], actual["mois"])] = actual
        station_rows.append(
            station_record(
                row, active.get(number), days, monthly, normals, years, per_year
            )
        )

    station_rows.sort(
        key=lambda r: (
            r["departement"],
            r["origine"] != "annexe_iii",
            r["numero_poste"],
        )
    )
    normal_list = [normal_sheet[key] for key in sorted(normal_sheet)]
    monthly_list = [monthly_sheet[key] for key in sorted(monthly_sheet)]
    write_workbook(station_rows, normal_list, monthly_list, output_path)
    print(
        f"{len(station_rows)} stations, "
        f"{collections.Counter(r['statut_poste'] for r in station_rows)}, "
        f"{collections.Counter(r['statut_normale'] for r in station_rows)}, "
        f"{len(normal_list)} normal rows, {len(monthly_list)} monthly rows"
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
