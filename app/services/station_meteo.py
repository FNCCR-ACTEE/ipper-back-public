"""Assignment of a weather station to a site (docs/dju-ajustement-climatique.md § 5).

The rule, per département of the site:

0. no representative point (no emprise, no positioned main address): no
   station, whatever its parcelles or manual address say, the site has to
   be located first;
1. one station: that one;
2. maritime commune (``Mer`` or ``Estuaire`` of the loi littoral list) and a
   ``Littoral`` station: the ``Littoral`` station;
3. one non-littoral station: that one;
4. altitude known: the non-littoral station nearest in altitude;
5. altitude unknown (IGN has no data for the point): no station, rather
   than a station that may not represent the site.

The altitude comes from the IGN elevation service (open, no key) for the
representative point of the site: a point on its emprise, or its main
address. The station stored on the site is the one of the annexe; its
replacement, when it is closed, is resolved at read time.
"""

import asyncio
from datetime import UTC, datetime
from http import HTTPStatus
import logging
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.enums.station_meteo_origine import StationMeteoOrigineEnum
from app.models import Adresse, CommuneLittorale, Site, StationMeteo
from app.models.site import SiteParcelle
from app.models.station_meteo import StationMeteoDepartement


logger = logging.getLogger(__name__)

IGN_ELEVATION_URL = (
    "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
)
IGN_ELEVATION_RESOURCE = "ign_rge_alti_wld"
IGN_BATCH_SIZE = 200  # 6-decimal points: ~4.7 kB of URL, the service rejects ~8 kB
IGN_COORDINATE_DECIMALS = 6  # ~10 cm, enough for an altitude
IGN_REQUESTS_PER_SECOND = 5  # paced for the whole process, whatever the concurrency
IGN_NO_DATA = -99999.0
IGN_TIMEOUT_SECONDS = 60.0
IGN_ATTEMPTS = 3  # per batch, on a 5xx or a network error (the service hiccups)
IGN_RETRY_WAIT_SECONDS = 5
COASTAL_CLASSES = ("Mer", "Estuaire")
LITTORAL_PART = "littoral"
# Municipal arrondissements (loi PLM) and their commune: addresses and
# cadastral references carry the arrondissement code, the loi littoral list
# and the annexe reason at the commune level.
ARRONDISSEMENTS = (
    ("13201", "13216", "13055"),  # Marseille
    ("69381", "69389", "69123"),  # Lyon
    ("75101", "75120", "75056"),  # Paris
)


_ign_gate: asyncio.Lock | None = None
_ign_gate_loop: asyncio.AbstractEventLoop | None = None
_ign_last_request: float = 0.0


def _gate() -> asyncio.Lock:
    """The lock pacing the IGN calls, created once per event loop."""
    global _ign_gate, _ign_gate_loop
    loop = asyncio.get_running_loop()
    if _ign_gate is None or _ign_gate_loop is not loop:
        _ign_gate, _ign_gate_loop = asyncio.Lock(), loop
    return _ign_gate


async def _paced_get(client: httpx.AsyncClient, params: dict) -> httpx.Response:
    """One elevation request, never closer than ``1 / IGN_REQUESTS_PER_SECOND``
    to the previous one of this process: the worker runs several site jobs
    at once and the service rate-limits the burst (429)."""
    global _ign_last_request
    async with _gate():
        loop = asyncio.get_running_loop()
        wait = _ign_last_request + 1 / IGN_REQUESTS_PER_SECOND - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await client.get(IGN_ELEVATION_URL, params=params)
        finally:
            _ign_last_request = loop.time()


async def _get_with_retries(client: httpx.AsyncClient, params: dict) -> httpx.Response:
    """One elevation request, retried on a server error, a rate limit (429)
    or a network error; any other client error (4xx) is ours and raises at
    once."""
    for attempt in range(1, IGN_ATTEMPTS + 1):
        try:
            response = await _paced_get(client, params)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            retryable = status == HTTPStatus.TOO_MANY_REQUESTS or status >= 500
            if not retryable or attempt == IGN_ATTEMPTS:
                raise
            logger.warning("IGN elevation retry %d: %s", attempt, error)
        except httpx.TransportError as error:
            if attempt == IGN_ATTEMPTS:
                raise
            logger.warning("IGN elevation retry %d: %s", attempt, error)
        await asyncio.sleep(IGN_RETRY_WAIT_SECONDS)
    raise RuntimeError("unreachable")  # pragma: no cover


def _coordinate(value: float) -> str:
    return f"{value:.{IGN_COORDINATE_DECIMALS}f}"


async def fetch_altitudes(
    points: list[tuple[float, float]],
    client: httpx.AsyncClient | None = None,
) -> list[float | None]:
    """Altitude (m) of each ``(lon, lat)`` from the IGN service, ``None``
    where it has no data. Batched and paced to the service limits: the
    points travel in the query string, so the batch size and the coordinate
    precision keep the URL under the length the service accepts, and every
    request of the process goes through the same rate gate."""
    if not points:
        return []
    result: list[float | None] = []
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=IGN_TIMEOUT_SECONDS)
    try:
        for start in range(0, len(points), IGN_BATCH_SIZE):
            batch = points[start : start + IGN_BATCH_SIZE]
            response = await _get_with_retries(
                client,
                params={
                    "lon": "|".join(_coordinate(p[0]) for p in batch),
                    "lat": "|".join(_coordinate(p[1]) for p in batch),
                    "resource": IGN_ELEVATION_RESOURCE,
                    "delimiter": "|",
                    "zonly": "true",
                },
            )
            for item in response.json()["elevations"]:
                z = item["z"] if isinstance(item, dict) else item
                result.append(
                    None if z is None or float(z) <= IGN_NO_DATA else float(z)
                )
    finally:
        if own_client:
            await client.aclose()
    return result


def departement_of(code_insee: str) -> str:
    """Département of an INSEE code: three digits overseas, two elsewhere
    (Corsica's 2A/2B included)."""
    return code_insee[:3] if code_insee.startswith("97") else code_insee[:2]


def commune_of(code_insee: str) -> str:
    """Commune of an INSEE code: the arrondissement codes of Paris, Lyon and
    Marseille map to their commune, any other code is already one."""
    for first, last, commune in ARRONDISSEMENTS:
        if first <= code_insee <= last:
            return commune
    return code_insee


def _part_of(station: StationMeteo) -> str:
    return (station.com_part or "").lower()


def pick_station(
    candidates: list[StationMeteo], altitude: float | None, coastal: bool
) -> StationMeteo | None:
    """Apply the assignment rule to the annexe stations of a département.

    ``altitude`` is ``None`` when the IGN has no data for the point: the
    station is then picked only when the rule needs no altitude (a single
    candidate), never by default."""
    if not candidates:
        return None
    littoral = [s for s in candidates if LITTORAL_PART in _part_of(s)]
    if coastal and littoral:
        return littoral[0]
    pool = [s for s in candidates if s not in littoral] or candidates
    if len(pool) == 1:
        return pool[0]
    if altitude is None:
        return None
    return min(pool, key=lambda s: abs((s.altitude_m or 0) - altitude))


async def site_point(db: AsyncSession, site_id: UUID) -> tuple[float, float] | None:
    """Representative ``(lon, lat)`` of a site: a point on its emprise, else
    the position of its main address."""
    point = func.coalesce(func.ST_PointOnSurface(Site.emprise), Adresse.position)
    stmt = (
        select(func.ST_X(point), func.ST_Y(point))
        .select_from(Site)
        .outerjoin(Adresse, Adresse.cle_interop_ban == Site.adresse_principale_id)
        .where(Site.id == site_id)
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None or row[0] is None:
        return None
    return float(row[0]), float(row[1])


def is_located(site: Site) -> bool:
    """Whether a loaded site (``adresse_principale`` included) has the
    representative point ``site_point`` reads: an emprise or a positioned
    main address. Parcelles and a manual address do not locate a site."""
    adresse = site.adresse_principale
    return site.emprise is not None or (
        adresse is not None and adresse.position is not None
    )


async def site_code_insee(db: AsyncSession, site: Site) -> str | None:
    """INSEE code of the site's commune: its main address, else the
    commune prefix of its first cadastral parcelle; an arrondissement code
    (Paris, Lyon, Marseille) is brought back to its commune."""
    code = None
    if site.adresse_principale_id:
        code = await db.scalar(
            select(Adresse.code_insee).where(
                Adresse.cle_interop_ban == site.adresse_principale_id
            )
        )
    if not code:
        reference = await db.scalar(
            select(SiteParcelle.reference_cadastrale)
            .where(SiteParcelle.site_id == site.id)
            .order_by(SiteParcelle.reference_cadastrale)
            .limit(1)
        )
        code = reference[:5] if reference else None
    return commune_of(code) if code else None


async def stations_of_departement(
    db: AsyncSession, departement: str
) -> list[StationMeteo]:
    """Annexe III stations serving a département, in annexe order."""
    stmt = (
        select(StationMeteo)
        .join(
            StationMeteoDepartement,
            StationMeteoDepartement.station_meteo_id == StationMeteo.numero_poste,
        )
        .where(
            StationMeteoDepartement.departement == departement,
            StationMeteo.origine == StationMeteoOrigineEnum.annexe_iii.value,
        )
        .order_by(StationMeteo.numero_poste)
        .options(selectinload(StationMeteo.remplacee_par))
    )
    return list((await db.execute(stmt)).scalars().all())


async def is_coastal(db: AsyncSession, code_insee: str) -> bool:
    classement = await db.scalar(
        select(CommuneLittorale.classement).where(
            CommuneLittorale.code_insee == code_insee
        )
    )
    return classement in COASTAL_CLASSES


async def assign_station(
    db: AsyncSession, site: Site, altitude: float | None, *, located: bool
) -> StationMeteo | None:
    """Store on the site the station the rule picks (and the altitude used).

    ``located`` says whether the site has a representative point (see
    ``site_point``): without one it gets no station, even when its
    parcelles name a commune, so that the user locates it. Returns the
    station, ``None`` when the site cannot be placed (not located, no
    commune known, no station for its département, or no altitude to
    choose between several). Flushes, never commits.
    """
    station = None
    code_insee = await site_code_insee(db, site) if located else None
    if code_insee:
        candidates = await stations_of_departement(db, departement_of(code_insee))
        station = pick_station(candidates, altitude, await is_coastal(db, code_insee))
    site.station_meteo_id = station.numero_poste if station else None
    site.altitude_m = round(altitude) if altitude is not None else None
    site.station_affectee_at = datetime.now(UTC)
    await db.flush()
    return station


async def refresh_site_station(db: AsyncSession, site_id: UUID) -> StationMeteo | None:
    """Altitude from the IGN service, then the assignment rule, for one site."""
    site = await db.get(Site, site_id)
    if site is None:
        return None
    point = await site_point(db, site_id)
    altitude = (await fetch_altitudes([point]))[0] if point else None
    return await assign_station(db, site, altitude, located=point is not None)
