"""Site creation flow of the MCP server, mirroring the front's "création de site".

The front does this work in the browser (vector tiles + turf.js); the MCP
server has no browser, so the same steps run here, on the same rules:

1. locate the parcels of a place (IGN Géoplateforme geocoding, then parcels
   around the point);
2. prepare a site from its parcels: union of the parcel emprises, RNB
   buildings whose emprise lies at least a quarter on it
   (:data:`RNB_IN_POLYGON_AREA_RATIO`, the map rule), their addresses, and a
   proposed grouping of contiguous RNB into buildings
   (:func:`regrouper_rnb`, the port of ``regroup-buildings.service.ts``);
3. build the regular ``SiteCreate`` payload from RNB ids: a building's
   emprise is the union of its RNB emprises, exactly what the front sends to
   ``POST /sites``. ``site_service.create_site_with_batiments`` then applies
   the same validations, computed fields and audit as the front.
"""

from collections.abc import Iterable
import math

from geoalchemy2.shape import to_shape
from shapely.geometry import (
    shape as shapely_shape,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.referentiel import RnbNotFoundError
from app.integrations.geoplateforme import geocodage
from app.schemas.adresse import AdresseResponse
from app.schemas.batiment import BatimentCreate
from app.schemas.referentiel import RNB_IN_POLYGON_AREA_RATIO, RnbItemResponse
from app.schemas.site import SiteCreate
from app.schemas.site_preparation import (
    BatimentProposeResponse,
    LocalisationCandidatResponse,
    ParcelleProcheResponse,
    RnbPrepareResponse,
    SiteMcpCreate,
    SitePreparationResponse,
)
from app.services.adresse_suggestion import RNBS_FOR_EMPRISE_LIMIT
from app.services.referentiel import (
    compute_emprise_from_parcelles,
    compute_emprise_union_for_refs,
    fetch_rnb_emprises_batch,
    fetch_rnbs_for_emprise,
    get_rnb_by_ids,
)
from app.utils.geometry import to_lambert_93


# Contiguity rule of the front (regroup-buildings.service.ts): two RNB belong
# to the same building when their footprints share an edge of at least this
# length, in metres.
MIN_SHARED_EDGE_M = 4.0
# Colinear segments further apart than this are not adjacent (10 cm).
MAX_PERPENDICULAR_DISTANCE_M = 0.1
# Bearings within this angle (or within it of the opposite direction) are colinear.
COLINEAR_BEARING_TOLERANCE_DEG = 1.0

# Parcels returned around each geocoding candidate.
PARCELLES_PAR_CANDIDAT = 3


# ---------------------------------------------------------------------------
# 1. Locate the parcels of a place
# ---------------------------------------------------------------------------


async def localiser_parcelles(
    q: str, citycode: str | None, limit: int
) -> list[LocalisationCandidatResponse]:
    """Geocode a place and list the cadastral parcels around each candidate."""
    candidats = await geocodage.rechercher(q, citycode, limit)
    result: list[LocalisationCandidatResponse] = []
    for candidat in candidats:
        parcelles = await geocodage.parcelles_au_point(
            candidat.longitude, candidat.latitude, PARCELLES_PAR_CANDIDAT
        )
        result.append(
            LocalisationCandidatResponse(
                label=candidat.label,
                type=candidat.type,
                score=round(candidat.score, 3),
                longitude=candidat.longitude,
                latitude=candidat.latitude,
                citycode=candidat.citycode,
                cle_interop_ban=candidat.cle_interop_ban,
                categories=candidat.categories,
                parcelles=[
                    ParcelleProcheResponse(
                        reference_cadastrale=p.reference_cadastrale,
                        distance_m=p.distance_m,
                        commune=p.commune,
                    )
                    for p in parcelles
                ],
            )
        )
    return result


# ---------------------------------------------------------------------------
# 2. Prepare a site from its parcels
# ---------------------------------------------------------------------------


def _rnb_geometry(rnb: RnbItemResponse) -> BaseGeometry | None:
    if rnb.emprise is None:
        return None
    return shapely_shape(
        {"type": rnb.emprise.type, "coordinates": rnb.emprise.coordinates}
    )


def _surface_m2(geometry: BaseGeometry | None) -> float | None:
    if geometry is None or geometry.is_empty:
        return None
    return round(to_lambert_93(geometry).area, 1)


def _first_ring(geometry: BaseGeometry) -> list[tuple[float, float]] | None:
    """Exterior ring of the (first) polygon, like the front's getCoordinatesFromGeometry."""
    if geometry.geom_type == "Polygon":
        return [(x, y) for x, y, *_ in geometry.exterior.coords]
    if geometry.geom_type == "MultiPolygon" and len(geometry.geoms) > 0:
        return [(x, y) for x, y, *_ in geometry.geoms[0].exterior.coords]
    return None


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Direction of a→b in degrees, clockwise from north (turf ``bearing``)."""
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1]))


def _shared_segment_length(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> float:
    """Length (m) of the part of segment ``a`` shared with segment ``b``.

    Port of ``calculateSharedSegmentLengthTurf`` on projected coordinates: the
    segments must be colinear (bearings equal or opposite within
    :data:`COLINEAR_BEARING_TOLERANCE_DEG`) and both ends of ``b`` must lie
    within :data:`MAX_PERPENDICULAR_DISTANCE_M` of the *line* of ``a``; the
    shared length is then the overlap of their signed projections on that
    line. This single computation covers every layout (two common corners,
    one common corner, shifted or nested segments), where the front's
    contact-point shortcut and its distance to the *bounded* segment return
    0 as soon as ``b`` goes past an end of ``a``.
    """
    length_a = _distance(a1, a2)
    if length_a == 0:
        return 0.0

    bearing_diff = abs((_bearing_deg(a1, a2) - _bearing_deg(b1, b2) + 180) % 360 - 180)
    if not (
        bearing_diff < COLINEAR_BEARING_TOLERANCE_DEG
        or bearing_diff > 180 - COLINEAR_BEARING_TOLERANCE_DEG
    ):
        return 0.0

    ux, uy = (a2[0] - a1[0]) / length_a, (a2[1] - a1[1]) / length_a

    def perpendicular_distance(p: tuple[float, float]) -> float:
        return abs((p[0] - a1[0]) * uy - (p[1] - a1[1]) * ux)

    if (
        perpendicular_distance(b1) > MAX_PERPENDICULAR_DISTANCE_M
        or perpendicular_distance(b2) > MAX_PERPENDICULAR_DISTANCE_M
    ):
        return 0.0

    def projection(p: tuple[float, float]) -> float:
        return (p[0] - a1[0]) * ux + (p[1] - a1[1]) * uy

    pa, pb = (
        sorted((projection(a1), projection(a2))),
        sorted((projection(b1), projection(b2))),
    )
    return max(0.0, min(pa[1], pb[1]) - max(pa[0], pb[0]))


def _sont_contigus(geometry_a: BaseGeometry, geometry_b: BaseGeometry) -> bool:
    """True when the two footprints share an edge of at least MIN_SHARED_EDGE_M."""
    ring_a, ring_b = _first_ring(geometry_a), _first_ring(geometry_b)
    if not ring_a or not ring_b:
        return False
    for i in range(len(ring_a) - 1):
        for j in range(len(ring_b) - 1):
            shared = _shared_segment_length(
                ring_a[i], ring_a[i + 1], ring_b[j], ring_b[j + 1]
            )
            if shared >= MIN_SHARED_EDGE_M:
                return True
    return False


def regrouper_rnb(rnbs: list[RnbItemResponse]) -> list[list[str]]:
    """Group contiguous RNB buildings, like the front's ``splitBatiments``.

    Builds the contiguity graph in Lambert 93 (metres) and returns its
    connected components, in the order of the input; RNB without emprise
    each form their own group.
    """
    ids = [rnb.rnb_id for rnb in rnbs]
    projected = {
        rnb.rnb_id: to_lambert_93(geometry)
        for rnb in rnbs
        if (geometry := _rnb_geometry(rnb)) is not None
    }
    adjacency: dict[str, set[str]] = {rnb_id: set() for rnb_id in ids}
    for i, id_a in enumerate(ids):
        for id_b in ids[i + 1 :]:
            if (
                id_a in projected
                and id_b in projected
                and _sont_contigus(projected[id_a], projected[id_b])
            ):
                adjacency[id_a].add(id_b)
                adjacency[id_b].add(id_a)

    visited: set[str] = set()
    groups: list[list[str]] = []
    for rnb_id in ids:
        if rnb_id in visited:
            continue
        group: list[str] = []
        stack = [rnb_id]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            group.append(current)
            stack.extend(sorted(adjacency[current] - visited, reverse=True))
        groups.append(group)
    return groups


def _adresses_candidates(rnbs: Iterable[RnbItemResponse]) -> list[AdresseResponse]:
    """Distinct BAN addresses of the RNB, in order of first appearance."""
    seen: dict[str, AdresseResponse] = {}
    for rnb in rnbs:
        for adresse in rnb.adresses:
            seen.setdefault(adresse.cle_interop_ban, adresse)
    return list(seen.values())


async def preparer_site(
    references: list[str],
    *,
    session: AsyncSession | None = None,
) -> SitePreparationResponse:
    """Parcels → RNB buildings (25 % rule) → proposed buildings and addresses.

    Args:
        references: Cadastral references of the parcels of the future site.
        session: Session of the request, so the referentiel reads ride on the
            connection it already holds.

    Raises:
        ParcelleNotFoundError: a reference is unknown to the referentiel (422).
        ReferentielUnavailableError: the referentiel tables are unavailable
            (503).
    """
    references = list(dict.fromkeys(references))
    site_emprise = await compute_emprise_from_parcelles(
        references, session=session, loc=("query", "parcelles")
    )
    site_geometry = to_shape(site_emprise) if site_emprise is not None else None

    rnbs: list[RnbItemResponse] = []
    if site_geometry is not None and not site_geometry.is_empty:
        rows = await fetch_rnbs_for_emprise(
            geom=site_geometry,
            ratio=RNB_IN_POLYGON_AREA_RATIO,
            limit=RNBS_FOR_EMPRISE_LIMIT,
            session=session,
        )
        rnb_ids = list(
            dict.fromkeys(row["rnb_id"] for row in rows if row.get("rnb_id"))
        )
        if rnb_ids:
            rnbs = await get_rnb_by_ids(rnb_ids, session=session)

    geometries = {rnb.rnb_id: _rnb_geometry(rnb) for rnb in rnbs}
    batiments = [
        BatimentProposeResponse(
            numero=numero,
            rnb_ids=group,
            surface_emprise_m2=_surface_m2(
                unary_union([g for rnb_id in group if (g := geometries[rnb_id])])
            ),
        )
        for numero, group in enumerate(regrouper_rnb(rnbs), start=1)
    ]
    return SitePreparationResponse(
        parcelles=references,
        surface_parcelles_m2=_surface_m2(site_geometry),
        rnbs=[
            RnbPrepareResponse(
                rnb_id=rnb.rnb_id,
                surface_emprise_m2=_surface_m2(geometries[rnb.rnb_id]),
                adresses=rnb.adresses,
            )
            for rnb in rnbs
        ],
        batiments_proposes=batiments,
        adresses_candidates=_adresses_candidates(rnbs),
    )


# ---------------------------------------------------------------------------
# 3. Build the regular creation payload from RNB ids
# ---------------------------------------------------------------------------


async def construire_site_create(
    payload: SiteMcpCreate,
    *,
    session: AsyncSession | None = None,
) -> SiteCreate:
    """Turn the RNB-based MCP payload into the ``SiteCreate`` of ``POST /sites``.

    Each building emprise is the union of its RNB emprises (what the front
    computes with turf before posting).

    Args:
        payload: The RNB-based payload of the MCP tool.
        session: Session of the request, so the referentiel reads ride on the
            connection it already holds.

    Raises:
        RnbNotFoundError: an RNB id has no emprise in the referentiel (422).
        ReferentielUnavailableError: the referentiel tables are unavailable
            (503), as opposed to an unknown id.
    """
    all_rnb_ids = [rnb_id for b in payload.batiments for rnb_id in b.rnb_ids]
    emprises = await fetch_rnb_emprises_batch(all_rnb_ids, session=session)
    missing = sorted(set(all_rnb_ids) - set(emprises))
    if missing:
        raise RnbNotFoundError(missing)

    # Same fields on both sides (shared bases): only the geometry differs.
    batiments = [
        BatimentCreate(
            **b.model_dump(exclude={"rnb_ids"}),
            emprise=compute_emprise_union_for_refs(b.rnb_ids, emprises),
            rnbs=list(dict.fromkeys(b.rnb_ids)),
        )
        for b in payload.batiments
    ]
    return SiteCreate(
        **payload.model_dump(exclude={"batiments", "parcelles"}),
        parcelles=list(dict.fromkeys(payload.parcelles)),
        batiments=batiments,
    )
