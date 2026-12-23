"""Address suggestions for RNB buildings, parcelles or an emprise.

Answers the "address of a building" field: given **one** of three input
families — a list of ``rnbId``, a list of cadastral ``reference`` or a GeoJSON
``emprise`` — returns addresses in two complementary types:

- **rattachee_rnb**: addresses linked to the RNB buildings of the request
  (``rnb.cle_interop_ban`` → ``adresse``), i.e. addresses declared for the
  buildings themselves;
- **proximite_parcelle**: addresses inside the query geometry or within
  ``rayonM`` of it, excluding the ``rattachee_rnb`` keys. This is what
  unblocks the 23 % of RNB buildings that have no resolvable address today.

Every suggestion carries ``distanceM``: the distance between the address point
and the query geometry (0 = inside), so both types follow one single rule.
The ``limit`` budget is *global*: the ``rattachee_rnb`` addresses are always
returned in full (even beyond the limit), the ``proximite_parcelle`` ones only
complete up to it.

The heavy lifting (radius search, distance ordering, "RNB in the union" rule)
is delegated to three spatial queries exposed by ``app.services.referentiel``,
each answered by SQL over the ``referentiel_*`` tables. Nothing is persisted
on this side.
A failure of the nearby search alone degrades the answer instead of failing it:
the ``rattachee_rnb`` addresses come from another query, are already known and
stay worth returning.
"""

import logging
import math
from typing import Any, Literal

from geoalchemy2.shape import to_shape
from pyproj import Geod
from shapely.errors import ShapelyError
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.adresse_suggestion_type import AdresseSuggestionTypeEnum
from app.exceptions.referentiel import (
    AdresseSuggestionEmpriseTooLargeError,
    AdresseSuggestionInvalidEmpriseError,
    AdresseSuggestionNoGeometryError,
    AdresseSuggestionParcelleNoGeometryError,
    AdresseSuggestionParcelleNotFoundError,
    AdresseSuggestionRnbNotFoundError,
    ReferentielUnavailableError,
    SingleFamilyRequiredError,
)
from app.schemas.adresse import AdresseResponse
from app.schemas.geojson import MultiPolygon, Point
from app.schemas.referentiel import (
    MAX_EMPRISE_EXTENT_M,
    RNB_IN_POLYGON_AREA_RATIO,
    RNBS_FOR_EMPRISE_LIMIT,
    AdresseSuggestionItemResponse,
    AdresseSuggestionListResponse,
    AdresseSuggestionQueryParams,
)
from app.services.referentiel import (
    detect_single_family,
    fetch_addresses_around,
    fetch_linked_addresses,
    fetch_parcelles_emprises_batch,
    fetch_rnb_data,
    fetch_rnbs_for_emprise,
)
from app.utils.geometry import geojson_to_shape


logger = logging.getLogger(__name__)

#: WGS84 ellipsoid, used for the geodesic bounding-box diagonal (metres).
_GEOD = Geod(ellps="WGS84")

#: Input family of a suggestion request (each family is exclusive).
InputFamily = Literal["rnb", "parcelle", "emprise"]

#: Fields a row must carry to be a displayable suggestion: the nullable
#: columns come back NULL, and a half address must not reach the front.
_DISPLAYABLE_FIELDS = (
    "cle_interop_ban",
    "numero",
    "nom_voie",
    "code_postal",
    "code_insee",
    "nom_commune",
    "lon",
    "lat",
    "distance_m",
)

#: Display order of the suggestion types: the enum declares them in order, so
#: the addresses attached to the RNB buildings of the request (always returned
#: in full) come first and the nearby ones complete the list.
_TYPE_ORDER: dict[AdresseSuggestionTypeEnum, int] = {
    suggestion_type: rank
    for rank, suggestion_type in enumerate(AdresseSuggestionTypeEnum)
}


def _detect_family(params: AdresseSuggestionQueryParams) -> InputFamily:
    """Return the single input family of the request.

    Raises:
        SingleFamilyRequiredError: No family provided.
        MultipleFamiliesError: Several families provided.
    """
    family = detect_single_family(
        rnbId=params.rnb_id,
        reference=params.reference,
        emprise=params.emprise,
    )
    return {"rnbId": "rnb", "reference": "parcelle", "emprise": "emprise"}[family]


def _union(geometries: list[BaseGeometry]) -> BaseGeometry | None:
    """Union a list of geometries, or ``None`` when there is none."""
    if not geometries:
        return None
    if len(geometries) == 1:
        return geometries[0]
    return unary_union(geometries)


def _rnb_query_geometry(rnb_rows: list[dict[str, Any]]) -> BaseGeometry | None:
    """Query geometry of the ``rnbId`` family: union of the RNB footprints.

    A RNB without emprise contributes its position instead (same semantics as
    the nearby search: "emprises (ou positions) RNB"); its addresses are still
    returned as ``rattachee_rnb``.
    """
    geometries: list[BaseGeometry] = []

    for row in rnb_rows:
        geometry = geojson_to_shape(row.get("emprise")) or geojson_to_shape(
            row.get("position")
        )
        if geometry is None:
            logger.warning(
                "RNB %s sans emprise ni position : exclu de la géométrie de requête",
                row.get("rnb_id"),
            )
            continue
        geometries.append(geometry)

    return _union(geometries)


def _emprise_geometry(emprise: MultiPolygon) -> BaseGeometry:
    """Build the shapely geometry of the provided emprise, or refuse it (400).

    The GeoJSON schema only checks the *shape* of the document: a ring of two
    points, a NaN coordinate or a self-intersecting polygon all pass it and
    would otherwise break much later (500 in shapely, 503 when PostGIS refuses
    the ``ST_Intersection``). None of that is a server failure.

    Raises:
        AdresseSuggestionNoGeometryError: The emprise is empty.
        AdresseSuggestionInvalidEmpriseError: The emprise is not a valid WGS84
            polygon (unusable coordinates, degenerate ring, self-intersection).
    """
    try:
        geometry = shapely_shape(
            {"type": emprise.type, "coordinates": emprise.coordinates}
        )
        min_lon, min_lat, max_lon, max_lat = geometry.bounds
        is_valid = geometry.is_valid
    except LookupError as exc:
        # shapely raises IndexError on a MultiPolygon mixing an empty polygon
        # part with a non-empty one (``[[], [[…]]]``).
        raise AdresseSuggestionInvalidEmpriseError("partie de polygone vide") from exc
    except (ValueError, TypeError, ShapelyError) as exc:
        raise AdresseSuggestionInvalidEmpriseError(str(exc)) from exc

    if geometry.is_empty:
        raise AdresseSuggestionNoGeometryError()

    if not all(
        math.isfinite(value) for value in (min_lon, min_lat, max_lon, max_lat)
    ) or not (-180 <= min_lon <= max_lon <= 180 and -90 <= min_lat <= max_lat <= 90):
        raise AdresseSuggestionInvalidEmpriseError("coordonnées hors WGS84")

    if not is_valid:
        raise AdresseSuggestionInvalidEmpriseError("géométrie auto-intersectée")

    return geometry


def _check_extent(geom: BaseGeometry) -> None:
    """Reject a query geometry whose bounding-box diagonal exceeds the budget.

    The cost of ``addresses_around`` grows with the area scanned (its GiST
    prefilter expands the whole bounding box), so a guard keeps the endpoint
    interactive whatever the caller sends.

    Raises:
        AdresseSuggestionNoGeometryError: The extent cannot be measured (a
            geometry outside WGS84 always has one: the guard must not be
            bypassable).
        AdresseSuggestionEmpriseTooLargeError: The extent is too large.
    """
    min_lon, min_lat, max_lon, max_lat = geom.bounds
    _, _, diagonal_m = _GEOD.inv(min_lon, min_lat, max_lon, max_lat)
    if not math.isfinite(diagonal_m):
        raise AdresseSuggestionNoGeometryError()
    if diagonal_m > MAX_EMPRISE_EXTENT_M:
        raise AdresseSuggestionEmpriseTooLargeError(diagonal_m, MAX_EMPRISE_EXTENT_M)


def _row_to_suggestion(
    row: dict[str, Any], suggestion_type: AdresseSuggestionTypeEnum
) -> AdresseSuggestionItemResponse | None:
    """Map one query row to a suggestion, or ``None`` when it is not usable.

    A row missing any of the ``_DISPLAYABLE_FIELDS`` (``numero`` and
    ``nom_voie`` are NULL on a handful of referentiel addresses, a position is
    never NULL today) cannot be rendered as a suggestion: it is skipped with a
    log rather than breaking the whole response. The nearby query drops those
    rows itself — its ``limit`` counts displayable addresses — so this stays
    the guard for the other queries and for whatever the referentiel returns.
    """
    missing = [field for field in _DISPLAYABLE_FIELDS if row.get(field) is None]
    if missing:
        logger.warning(
            "Suggestion ignorée pour l'adresse %s : champ(s) manquant(s) %s",
            row.get("cle_interop_ban"),
            ", ".join(missing),
        )
        return None

    return AdresseSuggestionItemResponse(
        type=suggestion_type,
        distance_m=float(row["distance_m"]),
        # Only the rattachee_rnb rows carry a rnb_id: a nearby address is not
        # attached to a building.
        rnb_id=(
            row.get("rnb_id")
            if suggestion_type is AdresseSuggestionTypeEnum.rattachee_rnb
            else None
        ),
        adresse=AdresseResponse(
            cle_interop_ban=row["cle_interop_ban"],
            numero=row["numero"],
            rep=row.get("rep"),
            nom_voie=row["nom_voie"],
            code_postal=row["code_postal"],
            code_insee=row["code_insee"],
            nom_commune=row["nom_commune"],
            nom_lieu_dit=row.get("nom_ld"),
            position=Point(type="Point", coordinates=[row["lon"], row["lat"]]),
        ),
    )


def _rank(item: AdresseSuggestionItemResponse) -> tuple[float, str]:
    """Best-row-wins key for an address returned by several RNB buildings."""
    return (item.distance_m, item.rnb_id or "")


def _sort_key(
    item: AdresseSuggestionItemResponse,
) -> tuple[int, float, str]:
    """Deterministic output ordering: type, then distance, then BAN key."""
    return (
        _TYPE_ORDER[item.type],
        item.distance_m,
        item.adresse.cle_interop_ban,
    )


def _suggestions_from_rows(
    rows: list[dict[str, Any]], suggestion_type: AdresseSuggestionTypeEnum
) -> list[AdresseSuggestionItemResponse]:
    """Map, deduplicate and sort the rows of one suggestion type.

    An address linked to several RNB buildings (or returned once per
    building) yields a single suggestion: the closest one wins, ties going to
    the smallest ``rnbId``.
    """
    best: dict[str, AdresseSuggestionItemResponse] = {}

    for row in rows:
        item = _row_to_suggestion(row, suggestion_type)
        if item is None:
            continue
        key = item.adresse.cle_interop_ban
        if key not in best or _rank(item) < _rank(best[key]):
            best[key] = item

    return sorted(best.values(), key=_sort_key)


async def suggest_adresses(
    params: AdresseSuggestionQueryParams,
    *,
    session: AsyncSession | None = None,
) -> AdresseSuggestionListResponse:
    """Build the address suggestions of one request.

    Args:
        params: Validated query parameters (one input family, radius, limit).
        session: Session of the request, so the referentiel reads ride on the
            connection it already holds.

    Returns:
        The suggestions of both types, sorted by type then distance then
        ``cleInteropBan``, and their per-type counts. ``limit`` is a global
        budget: ``rattachee_rnb`` addresses are always returned in full, the
        ``proximite_parcelle`` ones only complete what is left of it. A
        failure of the nearby search alone does not fail the request: it is
        logged and the ``rattachee_rnb`` addresses are returned without any
        ``proximite_parcelle`` suggestion.

    Raises:
        SingleFamilyRequiredError: No input family provided.
        MultipleFamiliesError: Several input families.
        AdresseSuggestionRnbNotFoundError: Unknown ``rnbId`` values.
        AdresseSuggestionParcelleNotFoundError: Unknown ``reference`` values.
        AdresseSuggestionParcelleNoGeometryError: No input parcelle has an
            emprise.
        AdresseSuggestionNoGeometryError: No usable geometry at all.
        AdresseSuggestionInvalidEmpriseError: Invalid WGS84 emprise.
        AdresseSuggestionEmpriseTooLargeError: Query extent above 5 km.
        ReferentielUnavailableError: The referentiel tables are unavailable
            (503). The nearby search alone never raises: it only shortens the
            response.
    """
    family = _detect_family(params)

    rnb_ids: list[str] = []

    if family == "rnb":
        requested_ids = list(dict.fromkeys(params.rnb_id or []))
        rnb_rows = await fetch_rnb_data(
            rnb_ids=requested_ids,
            session=session,
        )

        known_ids = {row["rnb_id"] for row in rnb_rows if row.get("rnb_id")}
        unknown_ids = [rnb_id for rnb_id in requested_ids if rnb_id not in known_ids]
        if unknown_ids:
            raise AdresseSuggestionRnbNotFoundError(unknown_ids)

        rnb_ids = sorted(known_ids)
        query_geometry = _rnb_query_geometry(rnb_rows)

    elif family == "parcelle":
        references = list(dict.fromkeys(params.reference or []))
        parcelle_fetch = await fetch_parcelles_emprises_batch(
            references, session=session
        )

        unknown_refs = [
            ref for ref in references if ref not in parcelle_fetch.known_refs
        ]
        if unknown_refs:
            raise AdresseSuggestionParcelleNotFoundError(unknown_refs)

        # Known parcelles without emprise contribute no geometry and are
        # skipped (the 400 is raised only when none of them has one).
        without_emprise = sorted(
            set(parcelle_fetch.known_refs) - set(parcelle_fetch.emprises)
        )
        if without_emprise:
            logger.warning(
                "Parcelles sans emprise, ignorées pour la géométrie de requête : %s",
                ", ".join(without_emprise),
            )

        geometries = [
            to_shape(parcelle_fetch.emprises[ref])
            for ref in sorted(references)
            if ref in parcelle_fetch.emprises
        ]
        if not geometries:
            raise AdresseSuggestionParcelleNoGeometryError(references)

        query_geometry = _union(geometries)

    else:
        emprise = params.emprise
        if emprise is None:  # pragma: no cover - _detect_family guarantees it
            raise SingleFamilyRequiredError(["rnbId", "reference", "emprise"])
        query_geometry = _emprise_geometry(emprise)

    if query_geometry is None or query_geometry.is_empty:
        # Only reachable for a RNB union without any geometry (RNB positions
        # and emprises are never empty in the referentiel).
        raise AdresseSuggestionNoGeometryError()

    _check_extent(query_geometry)

    if family != "rnb":
        # rattachee_rnb discovery: the RNB buildings belonging to the union of
        # the parcelles (or to the provided emprise), 25 % rule of the
        # "création de site" flow.
        rnb_rows = await fetch_rnbs_for_emprise(
            geom=query_geometry,
            ratio=RNB_IN_POLYGON_AREA_RATIO,
            limit=RNBS_FOR_EMPRISE_LIMIT,
            session=session,
        )
        rnb_ids = sorted({row["rnb_id"] for row in rnb_rows if row.get("rnb_id")})

    linked_rows = await fetch_linked_addresses(
        rnb_ids=rnb_ids,
        geom=query_geometry,
        session=session,
    )
    rattachee_rnb_all = _suggestions_from_rows(
        linked_rows, AdresseSuggestionTypeEnum.rattachee_rnb
    )

    # ``limit`` is a global budget and the rattachee_rnb addresses are never
    # dropped: they are returned in full, and the nearby ones only fill what
    # is left. Every rattachee_rnb key is excluded from the nearby search (not
    # only the ones kept by the budget), so an address is never suggested
    # twice.
    rattachee_rnb_keys = [item.adresse.cle_interop_ban for item in rattachee_rnb_all]
    remaining = max(0, params.limit - len(rattachee_rnb_all))
    proximite_parcelle_all: list[AdresseSuggestionItemResponse] = []
    if remaining:
        # A budget already spent needs no nearby search: its result would be
        # sliced away anyway, so the query is not run at all.
        #
        # The query caps its own answer at ``limit`` — a cap that counts
        # displayable suggestions, since the rows without a number or a street
        # name are filtered on the database side — and excludes the keys it is
        # given; the slice and the filter below keep the global budget and the
        # complementarity of the two types whatever the query returns.
        #
        # A failure of this single call degrades the response instead of
        # failing it: the rattachee_rnb addresses come from another query, are
        # already known and stay worth returning.
        try:
            nearby_rows = await fetch_addresses_around(
                geom=query_geometry,
                rayon_m=params.rayon_m,
                limit=remaining,
                exclude_keys=rattachee_rnb_keys,
                session=session,
            )
        except ReferentielUnavailableError:
            logger.warning(
                "Recherche d'adresses à proximité indisponible : seules les "
                "adresses rattachées aux bâtiments RNB sont retournées",
                exc_info=True,
            )
            nearby_rows = []

        already_suggested = set(rattachee_rnb_keys)
        proximite_parcelle_all = [
            item
            for item in _suggestions_from_rows(
                nearby_rows, AdresseSuggestionTypeEnum.proximite_parcelle
            )
            if item.adresse.cle_interop_ban not in already_suggested
        ][:remaining]

    items = sorted(rattachee_rnb_all + proximite_parcelle_all, key=_sort_key)

    return AdresseSuggestionListResponse(
        items=items,
        total=len(items),
        rattachee_rnb_total=len(rattachee_rnb_all),
        proximite_parcelle_total=len(proximite_parcelle_all),
    )
