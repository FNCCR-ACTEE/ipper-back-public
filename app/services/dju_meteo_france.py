"""Météo-France daily open data → monthly degree-days of the followed stations.

The dataset "données climatologiques de base quotidiennes" (data.gouv,
Etalab licence, no key) publishes one gzipped CSV per département and per
window: ``Q_<dep>_previous-<start>-<end>_RR-T-Vent.csv.gz`` (consolidated
history, refreshed monthly) and ``Q_<dep>_latest-<start>-<end>_RR-T-Vent.csv.gz``
(current and previous year, refreshed daily up to D-1). The years in the
names roll every January: they are discovered, never hardcoded. Corsica is a
single ``Q_20`` file, the overseas départements use three digits (Mayotte is
``985``).

Only the rows of the wanted stations are kept while streaming, so the large
``previous`` files (hundreds of MB each) never sit in memory.
"""

import asyncio
import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
import re
import zlib

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DjuMensuel
from app.services.dju_referentiel import upsert_rows
from app.utils.dju import degree_days


logger = logging.getLogger(__name__)

DATASET_URL = "https://www.data.gouv.fr/api/1/datasets/donnees-climatologiques-de-base-quotidiennes/"
FILE_PATTERN = re.compile(
    r"/Q_(?P<code>[0-9AB]+)_(?P<label>(?P<kind>previous|latest)-(?P<start>\d{4})-(?P<end>\d{4}))_RR-T-Vent\.csv\.gz$"
)
FIRST_ACTUAL_YEAR = 2021
DOWNLOAD_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 5
REQUEST_TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)
GZIP_WBITS = 16 + zlib.MAX_WBITS


@dataclass(frozen=True)
class MeteoFranceFile:
    """One resource of the dataset."""

    url: str
    code: str
    kind: str
    start: int
    end: int

    @property
    def label(self) -> str:
        """``previous-1950-2024`` or ``latest-2025-2026``: the ``source_fichier``."""
        return f"{self.kind}-{self.start}-{self.end}"


@dataclass
class DailyScan:
    """Daily (Tmin, Tmax) of the wanted stations and the last day seen per station."""

    daily: dict[str, dict[str, tuple[float, float]]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    last_day: dict[str, str] = field(default_factory=dict)


def file_code(numero_poste: str) -> str:
    """Code of the file that holds a station."""
    if numero_poste.startswith(("97", "98")):
        return numero_poste[:3]
    return numero_poste[:2]


def parse_file(url: str) -> MeteoFranceFile | None:
    match = FILE_PATTERN.search(url)
    if match is None:
        return None
    return MeteoFranceFile(
        url=url,
        code=match["code"],
        kind=match["kind"],
        start=int(match["start"]),
        end=int(match["end"]),
    )


async def list_files(
    client: httpx.AsyncClient, codes: set[str]
) -> list[MeteoFranceFile]:
    """The RR-T-Vent files of the dataset for the given département codes."""
    response = await client.get(DATASET_URL, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    files = []
    for resource in response.json()["resources"]:
        parsed = parse_file(resource["url"])
        if parsed is not None and parsed.code in codes:
            files.append(parsed)
    return files


async def iter_lines(client: httpx.AsyncClient, url: str):
    """Stream a gzipped file and yield its decoded lines."""
    decoder = zlib.decompressobj(GZIP_WBITS)
    pending = b""
    async with client.stream("GET", url, timeout=REQUEST_TIMEOUT) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            pending += decoder.decompress(chunk)
            *lines, pending = pending.split(b"\n")
            for line in lines:
                yield line.decode("utf-8")
    pending += decoder.flush()
    if pending.strip():
        yield pending.decode("utf-8")


async def scan_file(
    client: httpx.AsyncClient,
    url: str,
    wanted: set[str],
    first_day: str,
    scan: DailyScan,
) -> None:
    """Add the daily (TN, TX) since ``first_day`` of the wanted stations to ``scan``."""
    columns: dict[str, int] | None = None
    async for line in iter_lines(client, url):
        if not line:
            continue
        cells = line.rstrip("\r").split(";")
        if columns is None:
            columns = {name: index for index, name in enumerate(cells)}
            continue
        numero = cells[columns["NUM_POSTE"]]
        if numero not in wanted:
            continue
        day = cells[columns["AAAAMMJJ"]]
        if day > scan.last_day.get(numero, ""):
            scan.last_day[numero] = day
        tn, tx = cells[columns["TN"]], cells[columns["TX"]]
        if day >= first_day and tn and tx:
            scan.daily[numero][day] = (float(tn), float(tx))


async def scan_with_retries(
    client: httpx.AsyncClient,
    url: str,
    wanted: set[str],
    first_day: str,
) -> DailyScan:
    """Scan one file, starting over on a network error (the S3 streams stall now and then)."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        scan = DailyScan()
        try:
            await scan_file(client, url, wanted, first_day, scan)
            return scan
        except (httpx.HTTPError, zlib.error) as error:
            if attempt == DOWNLOAD_ATTEMPTS:
                raise
            logger.warning("Retry %d for %s: %s", attempt, url, error)
            await asyncio.sleep(RETRY_WAIT_SECONDS)
    return DailyScan()


def monthly_values(
    daily: dict[str, tuple[float, float]],
) -> dict[tuple[int, int], tuple[float, float, int]]:
    """Sum the daily degree-days by ``(annee, mois)``: (djch, djfr, measured days)."""
    monthly: dict[tuple[int, int], list] = defaultdict(lambda: [0.0, 0.0, 0])
    for day, (tn, tx) in daily.items():
        dj = degree_days(tn, tx)
        bucket = monthly[(int(day[:4]), int(day[4:6]))]
        bucket[0] += dj.chauffage
        bucket[1] += dj.refroidissement
        bucket[2] += 1
    return {key: (v[0], v[1], v[2]) for key, v in monthly.items()}


def monthly_rows(
    numero_poste: str,
    daily: dict[str, tuple[float, float]],
    source_label: str,
    years: set[int],
    computed_at: datetime,
) -> list[dict]:
    """``dju_mensuel`` rows of one station for the given years."""
    rows = []
    for (annee, mois), (djch, djfr, days) in sorted(monthly_values(daily).items()):
        if annee not in years or annee < FIRST_ACTUAL_YEAR:
            continue
        rows.append(
            {
                "station_meteo_id": numero_poste,
                "annee": annee,
                "mois": mois,
                "djch": round(djch, 1),
                "djfr": round(djfr, 1),
                "nombre_jours": days,
                "est_complet": days == calendar.monthrange(annee, mois)[1],
                "source_fichier": source_label,
                "calcule_at": computed_at,
            }
        )
    return rows


@dataclass
class RefreshOutcome:
    """What a pass over the Météo-France files produced.

    ``last_day`` is the last measured day of every station seen in the
    files; ``failed_files`` maps each file that could not be read (after
    the download retries, keyed ``Q_<code>_<label>``) to its error, and
    ``unscanned_stations`` are the stations those files should have
    carried, so that the caller does not take them for silent.
    """

    written: int = 0
    last_day: dict[str, str] = field(default_factory=dict)
    failed_files: dict[str, str] = field(default_factory=dict)
    unscanned_stations: set[str] = field(default_factory=set)


async def refresh_from_files(
    session: AsyncSession,
    client: httpx.AsyncClient,
    files: list[MeteoFranceFile],
    wanted: set[str],
    years: set[int],
) -> RefreshOutcome:
    """Recompute the months of ``years`` of the wanted stations from ``files``.

    Commits after every file: a file that cannot be read (network error or
    corrupt archive, after the download retries) is recorded in the outcome
    and the pass goes on with the next one, so the ~100 files already read
    are never lost to the one that fails.
    """
    outcome = RefreshOutcome()
    if not files or not years:
        return outcome
    first_day = f"{min(years)}0101"
    computed_at = datetime.now(UTC)
    for file in files:
        codes_wanted = {n for n in wanted if file_code(n) == file.code}
        if not codes_wanted:
            continue
        try:
            scan = await scan_with_retries(client, file.url, codes_wanted, first_day)
        except (httpx.HTTPError, zlib.error) as error:
            outcome.failed_files[f"Q_{file.code}_{file.label}"] = str(error)
            outcome.unscanned_stations |= codes_wanted
            logger.exception("Could not read %s, going on with the next file", file.url)
            continue
        for numero, day in scan.last_day.items():
            outcome.last_day[numero] = max(day, outcome.last_day.get(numero, ""))
        rows = [
            row
            for numero, daily in scan.daily.items()
            for row in monthly_rows(numero, daily, file.label, years, computed_at)
        ]
        if rows:
            outcome.written += await upsert_rows(
                session, DjuMensuel, rows, ["station_meteo_id", "annee", "mois"]
            )
        await session.commit()
        logger.info(
            "Scanned %s: %d stations, %d rows", file.label, len(scan.daily), len(rows)
        )
    return outcome
