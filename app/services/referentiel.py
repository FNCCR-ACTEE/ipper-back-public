"""Facade of the geographic reference data (RNB, BAN addresses, cadastre).

The public function set of this module is what the application uses: the six
consumer modules (``adresse``, ``adresse_suggestion``, ``site``,
``site_import``, ``site_preparation``, the referentiel route) call it without
knowing how the data is stored.

The data lives in the ``referentiel_*`` tables of the main database, read
through :mod:`app.services.referentiel_repository`, which asks the questions in
SQL. What this module adds on top of the rows — transformations, emprise
unions, suggestion ordering, the data semantics of each lookup (an unknown key
is absent from the answer, and becomes a 400 / 404 / 422 at the facade) — is
shared by every consumer.

Every function that reaches the data takes an optional ``session``: consumers
pass the session of their request (or worker task) so a referentiel read rides
on the connection they already hold, and code without one gets a short-lived
session.
"""

from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
import logging
from typing import Any, NamedTuple

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import MultiPolygon as ShapelyMultiPolygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import session_scope
from app.exceptions.base import Loc
from app.exceptions.referentiel import (
    MultipleFamiliesError,
    ParcelleNotFoundError,
    ReferentielParcelleNoReferencesProvidedError,
    ReferentielParcelleNotFoundError,
    ReferentielRnbNoIdsProvidedError,
    ReferentielUnavailableError,
    SingleFamilyRequiredError,
)
from app.schemas.adresse import AdresseResponse
from app.schemas.geojson import MultiPolygon, Point
from app.schemas.referentiel import (
    RNB_IN_POLYGON_AREA_RATIO,
    RNBS_FOR_EMPRISE_LIMIT,
    ParcelleDetailResponse,
    ParcelleItemResponse,
    RnbItemResponse,
)
from app.services import referentiel_repository
from app.utils.geometry import geojson_to_shape


logger = logging.getLogger(__name__)

#: Keys per referentiel query. The keys travel as one array parameter: 10 000
#: keeps a bulk import (thousands of references) at a handful of round trips
#: while staying far below the size of a query worth logging. It bounds the two
#: batch fetchers (RNB and parcelle emprises); the key lookups send whatever set
#: their caller built, in one query.
MAX_IDS_PER_QUERY = 10_000


@asynccontextmanager
async def _session_of(session: AsyncSession | None) -> AsyncGenerator[AsyncSession]:
    """The session a referentiel query runs on.

    Consumers pass the session of their request so the read rides on the
    connection they already hold. Code that has none — an MCP tool that
    touches no app table, a script — gets a short-lived session: the queries
    are read-only, and a call without a session is rare enough that the pool
    cost does not matter. A single ``AsyncSession`` is never used concurrently
    (SQLAlchemy does not support it): callers that fan out run their calls one
    after the other.
    """
    if session is not None:
        yield session
        return
    async with session_scope() as own_session:
        yield own_session


async def check_referentiel_ready() -> None:
    """Refuse to start a process on unreadable or empty referentiel tables.

    An environment whose tables are still empty would answer every suggestion
    with an empty list, and every site creation with a 422, instead of failing
    — invisible until someone complains. The probe is index-only and cheap (the
    three tables in one round trip), and it turns that silent failure into a
    startup error naming what is missing. Both entry points call it — the API
    (``app.main.app_lifespan``) and the worker (``app.worker.run``), which reads
    them too.

    Raises:
        RuntimeError: One of the ``referentiel_*`` tables cannot be read or is
            empty.
    """
    async with _session_of(None) as session:
        try:
            loaded = await referentiel_repository.referentiel_tables_loaded(session)
        except ReferentielUnavailableError as exc:
            # Nothing can be read at boot, whatever the reason (missing
            # migration, no permission, unreachable database): refuse to start
            # instead of serving empty answers to every request.
            raise RuntimeError(
                "The referentiel tables (referentiel_rnb, referentiel_adresse, "
                f"referentiel_parcelle) cannot be read ({exc.operation}): are "
                "the migrations applied, is the database reachable, and does "
                "the role have SELECT on them?"
            ) from exc
    empty = [table for table, has_rows in loaded.items() if not has_rows]
    if empty:
        raise RuntimeError(
            "These referentiel tables are empty: "
            + ", ".join(f"referentiel_{table}" for table in sorted(empty))
            + ". Load the dataset (make referentiel-sample-dev, or "
            "make referentiel-dataset-dev / python -m app.cli.load_e2e_data "
            "where the environment runs on the committed one; a full-dataset "
            "environment restores the dump)"
        )


def chunk_list[T](items: list[T], chunk_size: int) -> list[list[T]]:
    """Split a list into chunks of at most chunk_size items."""
    return [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]


def detect_single_family(**named_values: Any) -> str:
    """Return the name of the single provided input family.

    Enforces the "at least one family, at most one at a time" rule shared by
    multi-family referentiel endpoints: the keyword names are the public
    parameter names reported in the 400 error when none or several are
    provided.

    Raises:
        SingleFamilyRequiredError: Every family value is empty or ``None``.
        MultipleFamiliesError: More than one family value is provided.
    """
    provided = [name for name, value in named_values.items() if value]
    if not provided:
        raise SingleFamilyRequiredError(list(named_values))
    if len(provided) > 1:
        raise MultipleFamiliesError(provided)
    return provided[0]


def _parse_geojson_point(data: dict[str, Any]) -> Point:
    """Parse a GeoJSON Point into the response model."""
    return Point(type=data["type"], coordinates=data["coordinates"])


def _parse_geojson_multipolygon(data: dict[str, Any]) -> MultiPolygon | None:
    """Parse a GeoJSON MultiPolygon into the response model."""
    if data is None:
        return None
    return MultiPolygon(type=data["type"], coordinates=data["coordinates"])


def _parse_adresse(data: dict[str, Any]) -> AdresseResponse:
    """Parse an address row into the response model."""

    position_data = data.get("position")
    return AdresseResponse(
        cle_interop_ban=data["cle_interop_ban"],
        numero=data["numero"],
        rep=data.get("rep"),
        nom_voie=data["nom_voie"],
        code_postal=data["code_postal"],
        code_insee=data["code_insee"],
        nom_commune=data["nom_commune"],
        nom_lieu_dit=data.get("nom_ld"),
        position=_parse_geojson_point(position_data) if position_data else None,
    )


async def fetch_rnb_data(
    rnb_ids: list[str],
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Fetch RNB building data.

    One query over ``referentiel_rnb``, in the shape the rows are transformed
    from: GeoJSON geometries, ``cle_interop_ban`` array, ``hauteur`` in
    centimetres.

    Args:
        rnb_ids: List of RNB IDs to fetch
        session: Session to query the referentiel tables on

    Returns:
        List of RNB building data

    Raises:
        ReferentielRnbNoIdsProvidedError: If no RNB IDs are provided
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    if not rnb_ids:
        raise ReferentielRnbNoIdsProvidedError()

    async with _session_of(session) as db_session:
        return await referentiel_repository.fetch_rnb_rows(db_session, rnb_ids)


async def fetch_adresses_data(
    cle_interop_bans: set[str],
    *,
    session: AsyncSession | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch BAN address data, keyed by ``cle_interop_ban``.

    One query over ``referentiel_adresse``.

    Args:
        cle_interop_bans: Set of cle_interop_ban values to fetch
        session: Session to query the referentiel tables on

    Returns:
        Dictionary mapping cle_interop_ban to address data

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    if not cle_interop_bans:
        return {}

    async with _session_of(session) as db_session:
        rows = await referentiel_repository.fetch_adresse_rows(
            db_session, list(cle_interop_bans)
        )
    return {row["cle_interop_ban"]: row for row in rows}


def transform_rnb_response(
    rnb_data: list[dict[str, Any]],
    adresse_data: dict[str, dict[str, Any]],
) -> list[RnbItemResponse]:
    """Transform raw referentiel rows into RnbItemResponse objects.

    Args:
        rnb_data: Raw RNB building data
        adresse_data: Dictionary of address data by cle_interop_ban

    Returns:
        List of RnbItemResponse objects
    """
    items = []

    for rnb_item in rnb_data:
        # Extract cle_interop_bans from the RNB item
        cle_interop_bans = rnb_item.get("cle_interop_ban", [])

        # Filter to only include addresses that exist in our fetched data
        adresses: list[AdresseResponse] = []
        for ban_id in cle_interop_bans:
            if ban_id in adresse_data:
                adresses.append(_parse_adresse(adresse_data[ban_id]))

        # Parse position and emprise
        position_data = rnb_item["position"]
        emprise_data = rnb_item.get("emprise", None)

        item = RnbItemResponse(
            rnb_id=rnb_item["rnb_id"],
            position=_parse_geojson_point(position_data),
            emprise=_parse_geojson_multipolygon(emprise_data) if emprise_data else None,
            # Nullable column: absent from an older referentiels copy, and
            # still ``null`` for a height the referentiel has not filled in.
            hauteur=rnb_item.get("hauteur"),
            adresses=adresses,
        )

        items.append(item)

    return items


async def get_rnb_by_ids(
    rnb_ids: list[str],
    *,
    session: AsyncSession | None = None,
) -> list[RnbItemResponse]:
    """Get RNB buildings by IDs, with their addresses.

    This is the main entry point for the RNB proxy service. It:
    1. Fetches RNB building data
    2. Collects all unique cle_interop_ban values
    3. Fetches address data for those bans
    4. Transforms and correlates the data

    Args:
        rnb_ids: List of RNB IDs to fetch
        session: Session to query the referentiel tables on

    Returns:
        List of RnbItemResponse objects with buildings and enriched addresses

    Raises:
        ReferentielRnbNoIdsProvidedError: If no RNB IDs are provided
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    # Step 1: Fetch RNB data
    rnb_data = await fetch_rnb_data(rnb_ids=rnb_ids, session=session)

    if not rnb_data:
        # No buildings found, return empty list
        return []

    # Step 2: Collect unique cle_interop_ban values
    all_bans: set[str] = set()
    for item in rnb_data:
        bans = item.get("cle_interop_ban", [])
        all_bans.update(bans)

    # Step 3: Fetch address data
    adresse_data = await fetch_adresses_data(
        cle_interop_bans=all_bans,
        session=session,
    )

    # Step 4: Transform and correlate
    return transform_rnb_response(rnb_data, adresse_data)


async def fetch_parcelles_data(
    references: list[str],
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Fetch cadastral parcel data (reference + GeoJSON emprise).

    One query over ``referentiel_parcelle``.

    Args:
        references: List of reference_cadastrale values to fetch
        session: Session to query the referentiel tables on

    Returns:
        List of parcelle data, unknown references absent

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    if not references:
        return []

    async with _session_of(session) as db_session:
        return await referentiel_repository.fetch_parcelle_rows(db_session, references)


def _geojson_emprise_to_shape(
    emprise_data: dict[str, Any] | None,
) -> ShapelyMultiPolygon | None:
    """Convert a GeoJSON MultiPolygon (or Polygon) emprise to shapely.

    Kept separate from :func:`_geojson_emprise_to_wkb` because the WKB it
    produces carries no SRID: anything derived from the geometry (bounds,
    inner point) must be computed on the shapely object before wrapping.

    Args:
        emprise_data: GeoJSON dict with type and coordinates, or None

    Returns:
        A shapely MultiPolygon, or None if the input is missing or unusable
    """
    # Extract only type and coordinates (the crs member some sources add is
    # ignored); a degenerate document is refused by the helper (None), never
    # raised.
    geom = geojson_to_shape(emprise_data)
    if geom is None:
        return None
    # The DB column is MULTIPOLYGON; wrap a plain Polygon if the row carries one
    if geom.geom_type == "Polygon":
        return ShapelyMultiPolygon([geom])
    if geom.geom_type != "MultiPolygon":
        logger.warning("Unexpected emprise geometry type: %s, skipping", geom.geom_type)
        return None
    return geom


def _geojson_emprise_to_wkb(emprise_data: dict[str, Any] | None) -> WKBElement | None:
    """Convert a GeoJSON MultiPolygon (or Polygon) emprise to a WKBElement.

    Args:
        emprise_data: GeoJSON dict with type and coordinates, or None

    Returns:
        WKBElement or None if input is None
    """
    geom = _geojson_emprise_to_shape(emprise_data)
    if geom is None:
        return None
    return from_shape(geom)


def compute_emprise_union(
    wkb_elements: list[WKBElement],
) -> WKBElement | None:
    """Compute the geometric union of a list of WKBElement geometries.

    Args:
        wkb_elements: List of WKBElement geometries to union

    Returns:
        WKBElement of the union, or None if the list is empty
    """
    if not wkb_elements:
        return None
    if len(wkb_elements) == 1:
        return wkb_elements[0]
    geometries = [to_shape(wkb_el) for wkb_el in wkb_elements]
    union = unary_union(geometries)
    # Adjacent or overlapping parcelles merge into a single Polygon; the
    # emprise columns and GeoJSON schemas are MULTIPOLYGON, so wrap it.
    if union.geom_type == "Polygon":
        union = ShapelyMultiPolygon([union])
    return from_shape(union)


def compute_emprise_union_for_refs(
    references: Iterable[str],
    emprises: dict[str, WKBElement],
) -> WKBElement | None:
    """Compute the union of the emprises found for a set of references.

    Generic helper shared by the bulk site import (batched fetch kept
    upstream) and the site CRUD endpoints. References with no entry in
    *emprises* (unknown to the referentiel) are silently skipped.

    Args:
        references: References (parcelle reference_cadastrale or rnb_id)
            whose emprises should be unioned.
        emprises: Mapping of reference to emprise WKBElement, as returned by
            :func:`fetch_parcelles_emprises_batch` or
            :func:`fetch_rnb_emprises_batch`.

    Returns:
        WKBElement of the union, or None when no reference has an emprise.
    """
    unique_refs = set(references)
    wkb_list = [emprises[ref] for ref in sorted(unique_refs) if ref in emprises]
    return compute_emprise_union(wkb_list)


async def compute_emprise_from_parcelles(
    references: list[str],
    *,
    session: AsyncSession | None = None,
    loc: Loc | None = None,
) -> WKBElement | None:
    """Compute a site emprise as the union of its parcelles' emprises.

    Fetches each parcelle geometry and returns their geometric union. The
    request must fail rather than persist a site whose parcelles cannot be
    confirmed:

    - references the referentiel does not know raise
      :class:`ParcelleNotFoundError` (422, client input error);
    - an unavailable table raises
      :class:`ReferentielUnavailableError` (503) — a retryable infrastructure
      issue, which the facade raises before any unknown-ness can be trusted.
      The query answers in one round trip, so there is no partial state.

    References known to the referentiel but without a geometry contribute
    none and do not raise (the site is simply stored without emprise).

    The bulk site import deliberately keeps a tolerant behaviour instead
    (unknown parcelles are buffered, never fatal): it must not use this
    helper.

    Args:
        references: List of parcelle reference_cadastrale values.
        session: Session to query the referentiel tables on
        loc: Location of the references in the request (body field or query
            parameter), reported in the 422 error of an unknown reference.

    Returns:
        WKBElement of the union, or None when no reference has an emprise.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
        ParcelleNotFoundError: The referentiel does not know at least one
            requested reference.
    """
    if not references:
        return None

    parcelle_fetch = await fetch_parcelles_emprises_batch(references, session=session)

    invalid_refs = set(references) - parcelle_fetch.known_refs
    if invalid_refs:
        raise ParcelleNotFoundError(list(invalid_refs), loc=loc)

    return compute_emprise_union_for_refs(references, parcelle_fetch.emprises)


async def fetch_rnb_emprises_batch(
    rnb_ids: list[str],
    *,
    session: AsyncSession | None = None,
) -> dict[str, WKBElement]:
    """Batch-fetch RNB emprises.

    Collects emprise geometries for a list of RNB IDs, in chunks of at most
    ``MAX_IDS_PER_QUERY`` keys.

    Args:
        rnb_ids: List of RNB IDs to fetch emprises for
        session: Session to query the referentiel tables on

    Returns:
        Dictionary mapping rnb_id to its emprise WKBElement
        (IDs the referentiel does not know are omitted)

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable;
            there is no partial answer to fall back on.
    """
    if not rnb_ids:
        return {}

    unique_ids: list[str] = list(dict.fromkeys(rnb_ids))
    chunks = chunk_list(unique_ids, MAX_IDS_PER_QUERY)

    result: dict[str, WKBElement] = {}

    for chunk in chunks:
        rnb_data = await fetch_rnb_data(rnb_ids=chunk, session=session)
        for item in rnb_data:
            rnb_id = item.get("rnb_id")
            emprise_data = item.get("emprise")
            if rnb_id and emprise_data:
                wkb = _geojson_emprise_to_wkb(emprise_data)
                if wkb is not None:
                    result[rnb_id] = wkb

    return result


class ParcelleEmprisesResult(NamedTuple):
    """Result of a batch parcelle emprises fetch.

    A reference absent from all three members was queried successfully but
    is unknown to the parcelle referentiel.
    """

    emprises: dict[str, WKBElement]
    known_refs: set[str]
    failed_refs: set[str]


async def fetch_parcelles_emprises_batch(
    references: list[str],
    *,
    session: AsyncSession | None = None,
) -> ParcelleEmprisesResult:
    """Batch-fetch parcelle emprises.

    Collects emprise geometries for a list of cadastral references, in chunks
    of at most ``MAX_IDS_PER_QUERY`` keys.

    Args:
        references: List of reference_cadastrale values to fetch emprises for
        session: Session to query the referentiel tables on

    Returns:
        ParcelleEmprisesResult with:
        - emprises: reference_cadastrale -> emprise WKBElement
        - known_refs: references the referentiel knows, with or without emprise
        - failed_refs: always empty here — the query is all or nothing, so
          there is no partially known set. The bulk import fills it in when the
          whole fetch raises, to record references it could not verify.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
    """
    emprises: dict[str, WKBElement] = {}
    known_refs: set[str] = set()
    failed_refs: set[str] = set()

    if not references:
        return ParcelleEmprisesResult(emprises, known_refs, failed_refs)

    unique_refs: list[str] = list(dict.fromkeys(references))
    # References with control characters (e.g. newlines from malformed CSV
    # cells) cannot exist in the referentiel: the query would return nothing
    # for them anyway, and the callers rely on them being reported as unknown
    # rather than as a failure. Skipping them keeps the membership answer the
    # callers read ``known_refs`` for unambiguous.
    queryable_refs = [ref for ref in unique_refs if ref.isprintable()]
    chunks = chunk_list(queryable_refs, MAX_IDS_PER_QUERY)

    for chunk in chunks:
        parcelles_data = await fetch_parcelles_data(references=chunk, session=session)
        for item in parcelles_data:
            ref = item.get("reference_cadastrale")
            if not ref:
                continue
            known_refs.add(ref)
            emprise_data = item.get("emprise")
            if emprise_data:
                wkb = _geojson_emprise_to_wkb(emprise_data)
                if wkb is not None:
                    emprises[ref] = wkb

    return ParcelleEmprisesResult(emprises, known_refs, failed_refs)


async def get_parcelles_by_references(
    references: list[str] | None,
    *,
    session: AsyncSession | None = None,
) -> list[ParcelleItemResponse]:
    """Fetch cadastral parcelles (reference + emprise) for a map preview.

    Mirror of ``get_rnb_by_ids``: references unknown to the referentiel are
    simply absent from the result. Raises
    ``ReferentielParcelleNoReferencesProvidedError`` (400) when the list is
    empty, and propagates ``ReferentielUnavailableError`` (503) when the
    referentiel tables cannot be read.
    """
    if not references:
        raise ReferentielParcelleNoReferencesProvidedError()

    parcelles_data = await fetch_parcelles_data(
        references=list(dict.fromkeys(references)),
        session=session,
    )
    return [
        ParcelleItemResponse(
            reference_cadastrale=item["reference_cadastrale"],
            emprise=_geojson_emprise_to_wkb(item.get("emprise")),
        )
        for item in parcelles_data
        if item.get("reference_cadastrale")
    ]


async def _parcelle_shape(
    reference: str, *, session: AsyncSession | None = None
) -> BaseGeometry:
    """Fetch the footprint of one parcelle as a shapely geometry.

    Single gateway call shared by the parcelle detail endpoint and the RNB
    discovery of a parcelle, so both answer the same 404 for an unknown or
    geometry-less reference.

    Args:
        reference: Cadastral reference (IDU) of the parcelle.
        session: Session to query the referentiel tables on.

    Raises:
        ReferentielParcelleNotFoundError: The referentiel does not know the
            reference, or knows it without a usable emprise (404).
        ReferentielUnavailableError: The referentiel tables are unavailable
            (503).
    """
    parcelles_data = await fetch_parcelles_data(
        references=[reference],
        session=session,
    )
    item = next(
        (p for p in parcelles_data if p.get("reference_cadastrale") == reference),
        None,
    )
    if item is None:
        raise ReferentielParcelleNotFoundError(reference)

    geom = _geojson_emprise_to_shape(item.get("emprise"))
    if geom is None:
        logger.warning(
            "Parcelle %s known to the referentiel but without emprise", reference
        )
        raise ReferentielParcelleNotFoundError(reference)

    return geom


async def get_parcelle_by_reference(
    reference: str, *, session: AsyncSession | None = None
) -> ParcelleDetailResponse:
    """Footprint of one cadastral parcelle for the map (zoom + highlight).

    Returns the emprise, its bounding box and a point guaranteed to lie inside
    it (``representative_point``: the geometric centroid of a concave parcelle
    can fall outside of it).

    Raises ``ReferentielParcelleNotFoundError`` (404) when the referentiel
    does not know the reference, or knows it without a usable emprise, and
    propagates ``ReferentielUnavailableError`` (503) when the referentiel
    tables cannot be read.
    """
    geom = await _parcelle_shape(reference, session=session)
    min_x, min_y, max_x, max_y = geom.bounds
    inner_point = geom.representative_point()
    return ParcelleDetailResponse(
        reference_cadastrale=reference,
        emprise=from_shape(geom),
        bbox=[min_x, min_y, max_x, max_y],
        centroid=Point(type="Point", coordinates=[inner_point.x, inner_point.y]),
    )


async def get_rnbs_for_parcelle(
    reference: str, *, session: AsyncSession | None = None
) -> list[RnbItemResponse]:
    """List the RNB buildings attached to one cadastral parcelle.

    The discovery reuses the ratio of the "création de site" flow (and of the
    ``reference`` family of the address suggestions): a building is attached
    to the parcelle when at least ``RNB_IN_POLYGON_AREA_RATIO`` of its emprise
    area lies inside it. Unlike the suggestion flow, the ratio is applied to
    this parcelle alone, never to the union of a site's parcelles: a building
    straddling two parcelles without reaching the ratio in either of them is
    listed by neither. The buildings are then served with their full RNB data
    (position, emprise and addresses), nearest to the centroid of the parcelle
    emprise first.

    Args:
        reference: Cadastral reference (IDU) of the parcelle.
        session: Session to query the referentiel tables on.

    Returns:
        The RNB buildings attached to the parcelle, nearest first, or ``[]``
        when the parcelle carries none. ``RNBS_FOR_EMPRISE_LIMIT`` (1000) is
        the only cap.

    Raises:
        ReferentielParcelleNotFoundError: The referentiel does not know the
            reference, or knows it without a usable emprise (404).
        ReferentielUnavailableError: The referentiel tables are unavailable
            (503).
    """
    geom = await _parcelle_shape(reference, session=session)

    rows = await fetch_rnbs_for_emprise(
        geom=geom,
        ratio=RNB_IN_POLYGON_AREA_RATIO,
        limit=RNBS_FOR_EMPRISE_LIMIT,
        session=session,
    )

    discovered_ids = list(
        dict.fromkeys(row["rnb_id"] for row in rows if row.get("rnb_id"))
    )
    if not discovered_ids:
        return []

    items = {
        item.rnb_id: item
        for item in await get_rnb_by_ids(discovered_ids, session=session)
    }
    missing_ids = [rnb_id for rnb_id in discovered_ids if rnb_id not in items]
    if missing_ids:
        logger.warning(
            "RNBs discovered inside parcelle %s but absent from the referentiel: %s",
            reference,
            ", ".join(missing_ids),
        )

    # The discovery orders the buildings by distance to the parcelle centroid:
    # keep that order instead of the (arbitrary) order of the details answer.
    return [items[rnb_id] for rnb_id in discovered_ids if rnb_id in items]


# --------------------------------------------------------------------------- #
# Address suggestions: the spatial queries of the referentiel
# --------------------------------------------------------------------------- #
#
# Three SQL queries back the suggestion endpoint, held by
# :mod:`app.services.referentiel_repository`: the linked addresses of a set of
# RNB buildings, the displayable addresses around a geometry, and the RNB
# buildings lying inside a geometry. Each needs more than a key lookup (an
# exact radius rather than a bounding box, and ST_Intersection + ST_Area for
# the "RNB inside the union" rule), which is why they are SQL of their own. The
# WKB hex of each geometry is bound as a parameter and the SQL stamps the SRID
# (WGS84) in the query.


async def fetch_linked_addresses(
    rnb_ids: list[str],
    geom: BaseGeometry,
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Fetch the addresses linked to RNB buildings (rattachee_rnb suggestions).

    One row per (RNB, address) pair, each carrying ``rnb_id``, the full
    address and ``distance_m`` to *geom* (the query geometry, 0 when the
    address lies inside it). Addresses linked to several requested RNBs are
    returned once per RNB.

    Args:
        rnb_ids: RNB ids whose linked addresses should be returned.
        geom: Query geometry (shapely, WGS84).
        session: Session to query the referentiel tables on.

    Returns:
        The rows, or ``[]`` when *rnb_ids* is empty.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
    """
    if not rnb_ids:
        return []

    async with _session_of(session) as db_session:
        return await referentiel_repository.fetch_linked_address_rows(
            db_session, rnb_ids, geom
        )


async def fetch_addresses_around(
    geom: BaseGeometry,
    rayon_m: int,
    limit: int,
    exclude_keys: list[str] | None,
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Fetch the addresses inside or near *geom* (proximite_parcelle).

    Exact search radius (not a bounding box): rows are ordered by distance
    then ``cle_interop_ban`` on the database side. The ``p_limit`` cap counts
    *displayable* addresses: the rows without a number or a street name (which
    no suggestion could be built from) are filtered in SQL, before the cap, so
    the caller may ask for the exact number of suggestions it wants.

    Args:
        geom: Query geometry (shapely, WGS84).
        rayon_m: Search radius around *geom*, in metres.
        limit: Maximum number of rows.
        exclude_keys: ``cle_interop_ban`` values to leave out (the
            rattachee_rnb keys, so the two suggestion types stay
            complementary).
        session: Session to query the referentiel tables on.

    Returns:
        The rows, sorted by distance then ``cle_interop_ban``.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
    """
    async with _session_of(session) as db_session:
        return await referentiel_repository.fetch_addresses_around_rows(
            db_session, geom, rayon_m, limit, exclude_keys
        )


async def fetch_rnbs_for_emprise(
    geom: BaseGeometry,
    ratio: float,
    limit: int,
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """Fetch the RNB buildings belonging to *geom* (rattachee_rnb discovery).

    Applies the map business rule: a RNB belongs to the query when at least
    *ratio* of its emprise area lies inside *geom* — computed on the union of
    the input polygons, which is exactly what *geom* is. RNB buildings
    without an emprise cannot be classified and are excluded.

    Args:
        geom: Query geometry (shapely, WGS84), typically the union of the
            input parcelles or the provided emprise.
        ratio: Minimum share of the RNB emprise inside *geom* (0..1).
        limit: Maximum number of rows.
        session: Session to query the referentiel tables on.

    Returns:
        The rows (``rnb_id``, ``cle_interop_ban``, ``lon``, ``lat``),
        nearest to the centroid of *geom* first.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
    """
    async with _session_of(session) as db_session:
        # One row more than asked for: a full page is only a truncation if
        # something was left behind it.
        rows = await referentiel_repository.fetch_rnbs_for_emprise_rows(
            db_session, geom, ratio, limit + 1
        )
    # A parcel dense enough to fill the cap loses buildings silently
    # otherwise.
    if len(rows) > limit:
        logger.warning(
            "Referentiel query 'rnbs_for_emprise' returned its %d-row cap: "
            "the geometry holds more buildings than were returned",
            limit,
        )
        rows = rows[:limit]
    return rows
