"""Altitude of a list of sites from the IGN elevation service, and the weather station the
assignment rule of ``docs/dju-ajustement-climatique.md`` (§ 5) would pick for each of them.

Test script for the station assignment rule: it takes the CSV produced by the SQL queries of
the document (one site per line with a representative point of its footprint), asks the
Géoplateforme elevation service for the altitude of every point (open service, no key, 5 000
points per request, 5 requests per second) and applies the rule against the ``stations`` sheet
of ``stations_meteo_annexe3.xlsx`` and the official loi littoral list
``communes_loi_littoral.xlsx`` (both in ``app/db/data/dju``, loaded in IPPER by
``make load-dju``).

The rule, in order:

1. one station in the département: that one;
2. maritime commune (``Mer`` or ``Estuaire`` in the loi littoral list) and a ``Littoral``
   station: the ``Littoral`` station;
3. altitude known: among the non-littoral stations of the département, the one whose altitude
   is the nearest to the site's;
4. altitude unknown: the default station (first non-littoral station of the annexe).

Input CSV (``;`` separated, header required): ``id;nom;code_insee[;nom_commune];lon;lat[;…]``.

Usage::

    uv run --with requests python altitude_site.py sites.csv resultat.xlsx
"""

from __future__ import annotations

import csv
from pathlib import Path
import sys
import time

import httpx
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font


ELEVATION_URL = "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
ELEVATION_RESOURCE = "ign_rge_alti_wld"
BATCH_SIZE = 200  # the points travel in the URL, which the service caps around 8 kB
COORDINATE_DECIMALS = 6
REQUESTS_PER_SECOND = 5
NO_DATA = -99999.0
DATA_DIR = Path(__file__).resolve().parents[2] / "app" / "db" / "data" / "dju"
STATIONS_WORKBOOK = DATA_DIR / "stations_meteo_annexe3.xlsx"
COASTAL_WORKBOOK = DATA_DIR / "communes_loi_littoral.xlsx"
COASTAL_CLASSES = {"Mer", "Estuaire"}


def read_csv(path: str) -> list[dict[str, str]]:
    with open(path, encoding="utf-8") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def elevations(points: list[tuple[float, float]]) -> list[float | None]:
    """Altitude (m) of each (lon, lat), ``None`` where the service has no data."""
    result: list[float | None] = []
    for start in range(0, len(points), BATCH_SIZE):
        batch = points[start : start + BATCH_SIZE]
        response = httpx.get(
            ELEVATION_URL,
            params={
                "lon": "|".join(f"{p[0]:.{COORDINATE_DECIMALS}f}" for p in batch),
                "lat": "|".join(f"{p[1]:.{COORDINATE_DECIMALS}f}" for p in batch),
                "resource": ELEVATION_RESOURCE,
                "delimiter": "|",
                "zonly": "true",
            },
            timeout=60,
            follow_redirects=True,
        )
        response.raise_for_status()
        for item in response.json()["elevations"]:
            z = item["z"] if isinstance(item, dict) else item
            result.append(None if z is None or float(z) <= NO_DATA else float(z))
        time.sleep(1 / REQUESTS_PER_SECOND)
    return result


def load_coastal(path: Path) -> set[str]:
    """INSEE codes of the maritime communes of the loi littoral list."""
    sheet = load_workbook(path, read_only=True)["communes"]
    rows = iter(sheet.iter_rows(values_only=True))
    header = next(rows)
    coastal = set()
    for row in rows:
        record = dict(zip(header, row))
        if record["classement"] in COASTAL_CLASSES:
            coastal.add(str(record["code_insee"]).zfill(5))
    return coastal


def load_stations(path: Path) -> dict[str, list[dict]]:
    """Candidate stations by département, from the ``stations`` sheet (fallbacks resolved)."""
    sheet = load_workbook(path, read_only=True)["stations"]
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[0]
    stations = [dict(zip(header, row)) for row in rows[1:]]
    by_number = {s["numero_poste"]: s for s in stations}
    by_departement: dict[str, list[dict]] = {}
    for station in stations:
        if station["origine"] != "annexe_iii":
            continue
        effective = station["numero_poste"]
        if station["station_remplacee"] and station["remplacee_par"] in by_number:
            effective = station["remplacee_par"]
        candidate = {**station, "numero_effectif": effective}
        by_departement.setdefault(str(station["departement"]), []).append(candidate)
    return by_departement


def departement_of(code_insee: str) -> str:
    """Département of an INSEE code: three digits overseas, two elsewhere (2A/2B included)."""
    return code_insee[:3] if code_insee.startswith("97") else code_insee[:2]


def part_of(station: dict) -> str:
    return (station["com_part"] or "").lower()


def nearest(stations: list[dict], altitude: float | None) -> dict:
    """The station whose annexe altitude is the nearest; the first one when altitude is unknown."""
    if altitude is None:
        return stations[0]
    return min(stations, key=lambda s: abs((s["altitude_annexe"] or 0) - altitude))


def pick_station(
    candidates: list[dict], altitude: float | None, coastal: bool
) -> tuple[dict | None, str]:
    """Apply the § 5 rule and say which step decided."""
    if not candidates:
        return None, "aucune station pour ce département"
    if len(candidates) == 1:
        return candidates[0], "station unique du département"
    littoral = [s for s in candidates if "littoral" in part_of(s)]
    if coastal and littoral:
        return littoral[0], "commune littorale : station Littoral"
    pool = [s for s in candidates if s not in littoral] or candidates
    if altitude is None:
        return pool[0], "altitude inconnue : station par défaut"
    station = nearest(pool, altitude)
    return station, f"altitude {altitude:.0f} m : station la plus proche en altitude"


def main(sites_path: str, output_path: str) -> None:
    sites = read_csv(sites_path)
    coastal = load_coastal(COASTAL_WORKBOOK)
    stations = load_stations(STATIONS_WORKBOOK)
    points = [(float(s["lon"]), float(s["lat"])) for s in sites]
    altitudes = elevations(points)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "sites"
    columns = [
        "id",
        "nom",
        "code_insee",
        "lon",
        "lat",
        "altitude_m",
        "commune_littorale",
        "departement",
        "station_numero",
        "station_nom",
        "station_com_part",
        "station_altitude_m",
        "regle_appliquee",
    ]
    sheet.append(columns)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for site, altitude in zip(sites, altitudes):
        departement = departement_of(site["code_insee"])
        is_coastal = site["code_insee"] in coastal
        station, rule = pick_station(
            stations.get(departement, []), altitude, is_coastal
        )
        sheet.append(
            [
                site["id"],
                site["nom"],
                site["code_insee"],
                float(site["lon"]),
                float(site["lat"]),
                altitude,
                is_coastal,
                departement,
                station["numero_effectif"] if station else None,
                station["nom_annexe"] if station else None,
                station["com_part"] if station else None,
                station["altitude_annexe"] if station else None,
                rule,
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    workbook.save(output_path)
    known = [a for a in altitudes if a is not None]
    print(
        f"{len(sites)} sites, {len(known)} altitudes connues "
        f"(min {min(known):.0f} m, max {max(known):.0f} m), "
        f"{len(sites) - len(known)} sans donnée"
        if known
        else f"{len(sites)} sites, aucune altitude connue"
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
