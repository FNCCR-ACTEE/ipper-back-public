"""Loading of the DJU referential workbooks into the database.

The workbooks of ``app/db/data/dju`` are produced by ``scripts/dju``: the
annexe III stations with their frozen 2001-2020 normal and actual monthly
degree-days, and the loi littoral communes. Loading is an upsert, rerun
after a new decree or a new workbook; the monthly refresh
(``app.services.dju_refresh``) then keeps the actuals up to date.
"""

from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CommuneLittorale,
    DjuMensuel,
    DjuNormale,
    StationMeteo,
    StationMeteoDepartement,
)


DATA_DIR = Path(__file__).resolve().parent.parent / "db" / "data" / "dju"
STATIONS_WORKBOOK = DATA_DIR / "stations_meteo_annexe3.xlsx"
COASTAL_WORKBOOK = DATA_DIR / "communes_loi_littoral.xlsx"
UPSERT_CHUNK = 1000


def read_sheet(path: Path, sheet: str) -> list[dict]:
    """Rows of a sheet as dicts keyed by the header line."""
    worksheet = load_workbook(path, read_only=True)[sheet]
    rows = worksheet.iter_rows(values_only=True)
    header = next(rows)
    return [dict(zip(header, row)) for row in rows if any(v is not None for v in row)]


def _date(value: str | int | None) -> date | None:
    """``AAAAMMJJ`` cell of the workbook as a date."""
    if value is None:
        return None
    text = str(value)
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _station_values(record: dict, loaded_at: datetime) -> dict:
    is_active = record["statut_poste"] == "active"
    return {
        "numero_poste": record["numero_poste"],
        "nom_annexe": record["nom_annexe"],
        "nom_meteo_france": record["nom_meteo_france"],
        "zone_climatique": record["zone_climatique"],
        "com_part": record["com_part"],
        "altitude_m": record["altitude_annexe"],
        "position": (
            f"SRID=4326;POINT({record['lon_meteo_france']} {record['lat_meteo_france']})"
            if record["lon_meteo_france"] is not None
            and record["lat_meteo_france"] is not None
            else None
        ),
        "version_arrete": record["version_arrete"],
        "origine": record["origine"],
        "date_active_jusqua": None if is_active else _date(record["derniere_mesure"]),
        "est_remplacee": bool(record["station_remplacee"]),
        "remplacee_par_id": record["remplacee_par"] or None,
        "statut_normale": record["statut_normale"],
        "verifiee_at": loaded_at if is_active else None,
    }


def _merge_shared_stations(records: list[dict]) -> list[dict]:
    """One record per station: a station listed under two départements
    (Montsouris, Orly) keeps the first line and gathers the départements."""
    merged: dict[str, dict] = {}
    for record in records:
        station = merged.get(record["numero_poste"])
        if station is None:
            merged[record["numero_poste"]] = {
                **record,
                "departements": [str(record["departement"])],
            }
        else:
            station["departements"].append(str(record["departement"]))
    return list(merged.values())


async def upsert_rows(
    session: AsyncSession, model, rows: Iterable[dict], key: list[str]
) -> int:
    """Insert or update ``rows`` on the primary key, by chunks."""
    rows = list(rows)
    for start in range(0, len(rows), UPSERT_CHUNK):
        chunk = rows[start : start + UPSERT_CHUNK]
        statement = insert(model).values(chunk)
        update = {
            column: statement.excluded[column]
            for column in chunk[0]
            if column not in key
        }
        if update:
            statement = statement.on_conflict_do_update(index_elements=key, set_=update)
        else:
            statement = statement.on_conflict_do_nothing(index_elements=key)
        await session.execute(statement)
    return len(rows)


async def load_stations(session: AsyncSession, path: Path, loaded_at: datetime) -> dict:
    """Load the three station sheets. Fallback stations go first so the
    self-referencing link of the stations they replace always resolves."""
    stations = sorted(
        _merge_shared_stations(read_sheet(path, "stations")),
        key=lambda record: record["remplacee_par"] or "",
    )
    loaded = await upsert_rows(
        session,
        StationMeteo,
        (_station_values(record, loaded_at) for record in stations),
        ["numero_poste"],
    )
    departements = await upsert_rows(
        session,
        StationMeteoDepartement,
        (
            {"station_meteo_id": record["numero_poste"], "departement": departement}
            for record in stations
            for departement in record["departements"]
        ),
        ["station_meteo_id", "departement"],
    )
    normales = await upsert_rows(
        session,
        DjuNormale,
        (
            {
                "station_meteo_id": record["numero_poste"],
                "mois": record["mois"],
                "djch": record["djch"],
                "djfr": record["djfr"],
                "periode_reference": record["periode_reference"],
                "nombre_annees": record["nb_annees"],
                "calculee_at": loaded_at,
            }
            for record in read_sheet(path, "dju_normale")
        ),
        ["station_meteo_id", "mois"],
    )
    mensuels = await upsert_rows(
        session,
        DjuMensuel,
        (
            {
                "station_meteo_id": record["numero_poste"],
                "annee": record["annee"],
                "mois": record["mois"],
                "djch": record["djch"],
                "djfr": record["djfr"],
                "nombre_jours": record["nb_jours"],
                "est_complet": bool(record["complet"]),
                "source_fichier": record["source_fichier"],
                "calcule_at": loaded_at,
            }
            for record in read_sheet(path, "dju_mensuel")
        ),
        ["station_meteo_id", "annee", "mois"],
    )
    return {
        "stations": loaded,
        "departements": departements,
        "normales": normales,
        "mensuels": mensuels,
    }


async def load_communes(session: AsyncSession, path: Path) -> int:
    return await upsert_rows(
        session,
        CommuneLittorale,
        (
            {
                "code_insee": str(record["code_insee"]).zfill(5),
                "nom_commune": record["nom_commune"],
                "classement": record["classement"],
                "motif": record["motif"],
            }
            for record in read_sheet(path, "communes")
        ),
        ["code_insee"],
    )


async def load_workbooks(
    session: AsyncSession,
    loaded_at: datetime,
    stations_path: Path = STATIONS_WORKBOOK,
    coastal_path: Path = COASTAL_WORKBOOK,
) -> dict:
    """Load both workbooks; flushes, never commits."""
    counts = await load_stations(session, stations_path, loaded_at)
    counts["communes"] = await load_communes(session, coastal_path)
    return counts


async def is_loaded(session: AsyncSession) -> bool:
    """True once at least one station is in base."""
    return bool(await session.scalar(select(func.count()).select_from(StationMeteo)))
