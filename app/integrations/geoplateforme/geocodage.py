"""Client of the IGN Géoplateforme geocoding API.

Two calls, both public and keyless (the same service the front uses for its
map search box):

- ``GET /search``: free-text search on the ``address`` and ``poi`` indexes.
  An address hit carries the BAN interoperability key (``cle_interop_ban``)
  when it is a house number, which IPPER uses as the site address.
- ``GET /reverse?index=parcel``: cadastral parcels around a point, with the
  IDU (``reference_cadastrale`` of the ``referentiel_parcelle`` table) and
  the distance.

Only the ``address`` index honours the ``citycode`` filter; POI hits are
filtered on their own ``citycode`` list afterwards.
"""

from dataclasses import dataclass, field
import logging
from typing import Any

import httpx

from app.core.settings import get_geoplateforme_settings
from app.exceptions.geoplateforme import (
    GeoplateformeApiError,
    GeoplateformeTimeoutError,
)


logger = logging.getLogger(__name__)

# Only a house number carries a full BAN interoperability key (``<insee>_<voie>_<numero>``).
_ADDRESS_TYPE_HOUSENUMBER = "housenumber"
_INDEX_ADDRESS = "address"
_INDEX_POI = "poi"


@dataclass(frozen=True)
class GeocodageCandidat:
    """One geocoding hit, address or point of interest."""

    label: str
    type: str
    score: float
    longitude: float
    latitude: float
    citycode: str | None
    cle_interop_ban: str | None
    categories: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ParcelleProche:
    """A cadastral parcel found around a point."""

    reference_cadastrale: str
    distance_m: float
    commune: str | None


async def _get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    settings = get_geoplateforme_settings()
    url = f"{settings.geocodage_url.rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=settings.timeout) as client:
            response = await client.get(url, params=params)
    except httpx.TimeoutException as exc:
        raise GeoplateformeTimeoutError() from exc
    except httpx.HTTPError as exc:
        raise GeoplateformeApiError(str(exc)) from exc

    if response.status_code != 200:
        raise GeoplateformeApiError(f"HTTP {response.status_code} sur {path}")
    try:
        return response.json()
    except ValueError as exc:
        raise GeoplateformeApiError("réponse JSON illisible") from exc


def _first(value: Any) -> Any:
    """POI properties are lists (a POI may span several communes); take the first."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _candidat_from_feature(feature: dict[str, Any]) -> GeocodageCandidat | None:
    properties = feature.get("properties") or {}
    coordinates = (feature.get("geometry") or {}).get("coordinates") or []
    if len(coordinates) < 2:
        return None

    index = properties.get("_type")
    citycode = _first(properties.get("citycode"))
    if index == _INDEX_POI:
        label = properties.get("toponym") or ""
        commune = _first(properties.get("city"))
        if commune:
            label = f"{label} ({commune})"
        categories = properties.get("category") or []
        return GeocodageCandidat(
            label=label,
            type=_INDEX_POI,
            score=float(properties.get("score") or 0),
            longitude=float(coordinates[0]),
            latitude=float(coordinates[1]),
            citycode=str(citycode) if citycode else None,
            cle_interop_ban=None,
            categories=[str(category) for category in categories],
        )

    address_type = properties.get("type") or _INDEX_ADDRESS
    return GeocodageCandidat(
        label=properties.get("label") or "",
        type=address_type,
        score=float(properties.get("score") or 0),
        longitude=float(coordinates[0]),
        latitude=float(coordinates[1]),
        citycode=str(citycode) if citycode else None,
        cle_interop_ban=(
            properties.get("id") if address_type == _ADDRESS_TYPE_HOUSENUMBER else None
        ),
    )


async def rechercher(
    q: str, citycode: str | None, limit: int
) -> list[GeocodageCandidat]:
    """Free-text search on the address and POI indexes, best score first."""
    params: dict[str, Any] = {
        "q": q,
        "index": f"{_INDEX_ADDRESS},{_INDEX_POI}",
        "limit": limit,
    }
    if citycode:
        params["citycode"] = citycode
    payload = await _get("/search", params)

    candidats = [
        candidat
        for feature in payload.get("features") or []
        if (candidat := _candidat_from_feature(feature)) is not None
    ]
    if citycode:
        candidats = [c for c in candidats if c.citycode in (None, citycode)]
    return sorted(candidats, key=lambda c: c.score, reverse=True)[:limit]


async def parcelles_au_point(
    longitude: float, latitude: float, limit: int
) -> list[ParcelleProche]:
    """Cadastral parcels around a WGS84 point, nearest first."""
    payload = await _get(
        "/reverse",
        {"lon": longitude, "lat": latitude, "index": "parcel", "limit": limit},
    )
    parcelles: list[ParcelleProche] = []
    for feature in payload.get("features") or []:
        properties = feature.get("properties") or {}
        reference = properties.get("id")
        if not reference:
            continue
        parcelles.append(
            ParcelleProche(
                reference_cadastrale=str(reference),
                distance_m=float(properties.get("distance") or 0),
                commune=properties.get("city"),
            )
        )
    return sorted(parcelles, key=lambda p: p.distance_m)
