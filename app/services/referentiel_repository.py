"""SQL read path of the ``referentiel_*`` tables.

The questions the application asks of the geographic reference data, in SQL
against the tables of the main database: one round trip per lookup, no page
size. :mod:`app.services.referentiel` is the facade on top of it.

What the module answers:

* three key lookups (``rnb_id``, ``cle_interop_ban``, ``reference_cadastrale``);
* the three spatial queries (``linked_addresses``, ``addresses_around``,
  ``rnbs_for_emprise``), each carrying the reasoning behind its ``ST_Expand``
  prefilter or its displayable predicate, next to the SQL it explains.

Two properties worth naming:

* **the geometry is bound, not re-normalised**: the caller passes a shapely
  geometry (WGS84) as WKB hex and the SQL stamps the SRID with
  ``ST_GeomFromWKB(decode(:geom, 'hex'), 4326)``;
* **no silent truncation**: the queries keep their own ``LIMIT``, the only cap.
  A caller that needs to tell a full page from a truncated one asks for one row
  more than it wants, which is what the facade does.

Every infrastructure failure (connection loss, statement timeout, missing
table, permission denied) is raised as
:class:`~app.exceptions.referentiel.ReferentielUnavailableError` (503). Data
semantics are separate: an unknown key is simply absent from the result, and
the facade turns that into a 400 / 404 / 422.

The row shape of each function is the one the facade and its consumers expect
(``rnb_id``, ``cle_interop_ban``, ``lon``, ``lat``, ``distance_m``, …), so the
transformations above this module are written once.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
from typing import Any

from geoalchemy2.shape import from_shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import text
from sqlalchemy.exc import (
    DBAPIError,
    TimeoutError as PoolTimeoutError,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import SRID_WGS_84
from app.core.settings import get_rnb_referentiel_settings
from app.exceptions.referentiel import ReferentielUnavailableError


logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Key lookups
# --------------------------------------------------------------------------- #

#: RNB buildings by id. ``hauteur`` is nullable (centimetres) and so is
#: ``emprise`` (a building without a footprint still exists in the registry);
#: ``position`` is not. Ordered by ``rnb_id`` so that the answer — and the
#: suggestions built from it — is deterministic.
#:
#: ``15`` is the precision the geometry serialisation keeps (``CAST(geom AS
#: json)``). It matters to the data-diff comparison: the default of a
#: one-argument ``ST_AsGeoJSON`` is 9 since PostGIS 3.0, and rounding the
#: coordinates there would make an untouched row look changed.
FETCH_RNB = text(
    """
    SELECT rnb_id,
           cle_interop_ban,
           hauteur,
           ST_AsGeoJSON(emprise, 15)::json AS emprise,
           ST_AsGeoJSON(position, 15)::json AS position
    FROM referentiel_rnb
    WHERE rnb_id = ANY(CAST(:rnb_ids AS text[]))
    ORDER BY rnb_id
    """
)

#: BAN addresses by interoperability key (same 15-decimal precision: positions
#: rebuilt from a rounded GeoJSON would differ from the ones stored in
#: ``adresse``, and the sync would rewrite every referenced row).
FETCH_ADRESSE = text(
    """
    SELECT cle_interop_ban,
           numero,
           rep,
           nom_voie,
           code_postal,
           code_insee,
           nom_commune,
           nom_ld,
           ST_AsGeoJSON(position, 15)::json AS position
    FROM referentiel_adresse
    WHERE cle_interop_ban = ANY(CAST(:cle_interop_bans AS text[]))
    ORDER BY cle_interop_ban
    """
)

#: Cadastral parcels by reference. ``emprise`` is nullable: a reference known
#: without an outline is a row, not a 404 (the facade decides).
FETCH_PARCELLE = text(
    """
    SELECT reference_cadastrale,
           ST_AsGeoJSON(emprise, 15)::json AS emprise
    FROM referentiel_parcelle
    WHERE reference_cadastrale = ANY(CAST(:references AS text[]))
    ORDER BY reference_cadastrale
    """
)

#: Health probe of ``referentiel_rnb``: is the dataset loaded at all? Postgres
#: evaluates the ``EXISTS`` as a ``LIMIT 1`` subplan, so the sequential scan
#: stops at the first tuple it finds: one row read, no ``count``, whatever the
#: size of the table. Cheap enough to run on every health call — unless the
#: table was just emptied and not vacuumed yet, which makes the scan walk its
#: dead tuples to the end.
HAS_RNB = text("SELECT EXISTS (SELECT 1 FROM referentiel_rnb)")

#: Same probe for the address table (health only).
HAS_ADRESSE = text("SELECT EXISTS (SELECT 1 FROM referentiel_adresse)")

#: Startup guard: the three tables in one round trip, since a process reading
#: the referentiel from the tables needs all of them — an empty
#: ``referentiel_parcelle`` boots fine and then answers 422 to every site
#: creation. An unreadable table fails the whole statement, which is what the
#: guard wants too.
HAS_TABLES = text(
    """
    SELECT EXISTS (SELECT 1 FROM referentiel_rnb) AS rnb,
           EXISTS (SELECT 1 FROM referentiel_adresse) AS adresse,
           EXISTS (SELECT 1 FROM referentiel_parcelle) AS parcelle
    """
)

#: Budget of one referentiel query, in milliseconds, set for the duration of
#: that query only. A query that rides the caller's pooled connection must be
#: bounded, or a pathological plan pins it until the client gives up.
SET_QUERY_TIMEOUT = text(
    "SELECT set_config('statement_timeout', CAST(:timeout_ms AS text), true)"
)
#: Reads the session's current budget, so it can be restored exactly.
CURRENT_QUERY_TIMEOUT = text("SELECT current_setting('statement_timeout')")


# --------------------------------------------------------------------------- #
# Spatial queries
# --------------------------------------------------------------------------- #

#: Addresses linked to the RNB buildings, whatever their labels.
#:
#: One row per (RNB, address) pair, with the distance from the address to the
#: query geometry (0 when the address lies inside it). The addresses come from
#: the building's own ``cle_interop_ban`` array: they are returned whatever
#: their labels, unlike the tier 2 proximity search — they describe the
#: building the caller is already showing, so the displayable predicate must
#: not apply to them.
LINKED_ADDRESSES = text(
    """
    WITH q AS (SELECT ST_GeomFromWKB(decode(:geom, 'hex'), 4326) AS g)
    SELECT r.rnb_id, a.cle_interop_ban, a.numero, a.rep, a.nom_voie,
           a.code_postal, a.code_insee, a.nom_commune, a.nom_ld,
           ST_X(a.position) AS lon, ST_Y(a.position) AS lat,
           CASE WHEN a.position IS NULL THEN NULL
                ELSE ST_Distance(a.position::geography, q.g::geography) END
             AS distance_m
    FROM referentiel_rnb r
    JOIN referentiel_adresse a ON a.cle_interop_ban = ANY (r.cle_interop_ban)
    CROSS JOIN q
    WHERE r.rnb_id = ANY (CAST(:rnb_ids AS text[]))
    ORDER BY r.rnb_id, a.cle_interop_ban   -- deterministic output
    """
)

#: The tier 2 proximity suggestions: the addresses inside or near the query
#: geometry.
#:
#: Exact search radius (not a bounding box): rows are ordered by distance then
#: ``cle_interop_ban``, so that the truncation by ``limit`` is reproducible.
ADDRESSES_AROUND = text(
    """
    WITH q AS (SELECT ST_GeomFromWKB(decode(:geom, 'hex'), 4326) AS g)
    SELECT a.cle_interop_ban, a.numero, a.rep, a.nom_voie, a.code_postal,
           a.code_insee, a.nom_commune, a.nom_ld,
           ST_X(a.position) AS lon, ST_Y(a.position) AS lat,
           ST_Distance(a.position::geography, q.g::geography) AS distance_m
    FROM referentiel_adresse a, q
    WHERE a.position IS NOT NULL
      -- Label predicate (ipper's _DISPLAYABLE_FIELDS), applied *before* the
      -- limit: an unlabelled address is not a suggestion, and it must not
      -- consume one of the limit slots of the ones that are.
      AND a.numero IS NOT NULL
      AND a.nom_voie IS NOT NULL
      AND a.code_postal IS NOT NULL
      AND a.code_insee IS NOT NULL
      AND a.nom_commune IS NOT NULL
      -- GiST prefilter, mandatory: ST_DWithin on geography alone cannot use
      -- the index (seq scan, ~8 s). ST_Expand takes one delta per axis, and
      -- the two deltas are not the same:
      --   * a degree of longitude is 111320 m at the equator and shorter
      --     elsewhere: divide by cos(latitude), taken at the most distant
      --     parallel of the query geometry so that it is never over-estimated;
      --   * a degree of latitude is 110574 m at best (it grows towards the
      --     poles), so the same delta cannot be reused on the north/south
      --     axis: a point 100 m due north of a geometry at the equator is
      --     0.000904 deg N away, more than the 0.000898 deg of rayon/111320.
      -- Both deltas are the largest needed ones: the prefilter never drops an
      -- address that ST_DWithin would keep.
      AND a.position && ST_Expand(q.g,
            (CAST(:rayon_m AS double precision) / 111320.0) / greatest(least(
              cos(radians(ST_YMax(ST_Envelope(q.g)))),
              cos(radians(ST_YMin(ST_Envelope(q.g))))), 0.05),
            CAST(:rayon_m AS double precision) / 110574.0)
      AND ST_DWithin(a.position::geography, q.g::geography,
                     CAST(:rayon_m AS double precision))
      -- The exclusion defaults to '{}'; a NULL argument is folded into the
      -- empty list instead of dropping every row ("<> all (null)" is NULL).
      AND a.cle_interop_ban <> all (coalesce(CAST(:exclude_keys AS text[]),
                                            '{}'::text[]))
    ORDER BY distance_m, a.cle_interop_ban   -- deterministic truncation
    LIMIT CAST(:limit AS integer)
    """
)

#: The RNB buildings attached to a geometry — the "création de site" rule, with
#: the ratio the caller passes (``RNB_IN_POLYGON_AREA_RATIO``).
#:
#: A RNB belongs to the query when at least ``ratio`` of its footprint area
#: lies inside the query geometry (the union of the input polygons — the caller
#: passes the union, so the ratio is measured on one geometry). The ratio is
#: measured on ``geography``, mirroring ``turf.intersect`` + ``turf.area`` on
#: the front-end. Buildings without a footprint cannot be classified and are
#: excluded by the intersection itself.
RNBS_FOR_EMPRISE = text(
    """
    WITH q AS (SELECT ST_GeomFromWKB(decode(:geom, 'hex'), 4326) AS g)
    SELECT r.rnb_id, r.cle_interop_ban, ST_X(r.position) AS lon,
           ST_Y(r.position) AS lat
    FROM referentiel_rnb r, q
    WHERE r.emprise && q.g                 -- GiST (idx_referentiel_rnb_emprise)
      AND ST_Intersects(r.emprise, q.g)    -- short-circuit before ST_Intersection
      AND ST_Area(r.emprise) > 0
      AND ST_Area(ST_Intersection(r.emprise, q.g)::geography)
          / ST_Area(r.emprise::geography) >= CAST(:ratio AS double precision)
    ORDER BY ST_Distance(r.position::geography, ST_Centroid(q.g)::geography),
             r.rnb_id
    LIMIT CAST(:limit AS integer)
    """
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def query_timeout_ms() -> int:
    """Budget of one referentiel query, in milliseconds (``0`` disables it).

    Without it a pathological plan (a wide ``addresses_around`` scan, a lock
    wait) would pin a pooled connection until the client gave up.
    """
    return get_rnb_referentiel_settings().referentiel_query_timeout_ms


def geometry_param(geom: BaseGeometry) -> str:
    """Hex WKB of a geometry, the form the spatial queries bind.

    ``ST_GeomFromWKB(decode(:geom, 'hex'), 4326)`` stamps the SRID on the
    server side: the payload stays a plain hex string, which no driver has to
    know how to adapt (a ``WKBElement`` bound through ``text()`` would be
    handed to the driver as-is).
    """
    return from_shape(geom, srid=SRID_WGS_84).desc


#: Failures that mean "the reference data cannot be read right now": the driver
#: itself (connection lost, statement timeout, cancelled query, missing table or
#: permission) and the pool (no connection available in time). They are
#: retryable, so they become a 503.
#:
#: Deliberately **not** every ``SQLAlchemyError``: a client-side misuse of the
#: session (``InvalidRequestError``, ``StatementError``) must surface as a 500 —
#: it is a bug in the caller, not an incident, and dressing it as "données
#: indisponibles" would send the on-call to the wrong place.
UNAVAILABLE_ERRORS = (DBAPIError, PoolTimeoutError)


@asynccontextmanager
async def _statement_scope(session: AsyncSession) -> AsyncGenerator[None]:
    """Run the wrapped statements inside a SAVEPOINT of the caller's session.

    A referentiel read rides the caller's transaction — that is the point of
    threading the session down. PostgreSQL considers a transaction failed as
    soon as one of its statements raises, and refuses every following one with
    ``InFailedSqlTransaction`` (25P02) until it is rolled back: without a
    savepoint, a single broken read — a statement timeout behind a lock, a
    permission error — would take the caller's request down with it, and defeat
    the callers that degrade gracefully around a failed referentiel read (the
    import warning, the suggestion endpoint's nearby search).

    The savepoint is taken on the connection rather than with
    ``Session.begin_nested()``: the latter flushes the session's pending writes
    before it emits the ``SAVEPOINT``, so the caller's unflushed INSERTs would
    land in the middle of a read (taking their locks earlier) and a constraint
    error would be reported as a referentiel outage. ``no_autoflush`` is what
    keeps the queries of this module from flushing too: since SQLAlchemy 2.1
    every ``Session.execute`` autoflushes, raw SQL included (only ORM
    statements did before). A rollback of the savepoint would otherwise
    silently discard the caller's pending writes.

    The savepoint is taken even on a session that has not begun a transaction
    yet: the read would begin one anyway, and the very first statement of a
    request may be the one that fails.
    """
    connection = await session.connection()
    async with connection.begin_nested():
        with session.no_autoflush:
            yield


@asynccontextmanager
async def query_budget(session: AsyncSession, timeout_ms: int) -> AsyncGenerator[None]:
    """Bound one query with ``statement_timeout``, and restore it afterwards.

    Public because the write repository
    (:mod:`app.services.referentiel_write_repository`) puts the same budget
    around its statements: a write that waits on a lock — a dataset swap takes
    ``ACCESS EXCLUSIVE`` — must not pin a pooled connection either.

    ``SET LOCAL`` is transaction-scoped: the budget must not leak into the
    caller's own queries, which share this session. The previous value is read
    first and put back, so nesting two referentiel calls (a parcelle lookup
    then the RNB details) restores exactly what each of them found.

    Nothing is restored when the wrapped query raised: the budget is installed
    inside the savepoint of :func:`_statement_scope`, so rolling that savepoint
    back (which is what happens on any failure) drops the ``SET LOCAL`` with
    it. Attempting the restore anyway would add a guaranteed failure — and its
    error span — for nothing.
    """
    if timeout_ms <= 0:
        yield
        return

    previous = (await session.execute(CURRENT_QUERY_TIMEOUT)).scalar_one()
    await session.execute(SET_QUERY_TIMEOUT, {"timeout_ms": str(int(timeout_ms))})
    completed = False
    try:
        yield
        completed = True
    finally:
        if completed:
            await session.execute(SET_QUERY_TIMEOUT, {"timeout_ms": str(previous)})


async def _fetch_all(
    session: AsyncSession,
    statement: Any,
    params: dict[str, Any],
    *,
    operation: str,
) -> list[dict[str, Any]]:
    """Run a query and return its rows as plain dicts.

    Every driver or pool failure becomes a
    :class:`~app.exceptions.referentiel.ReferentielUnavailableError` (503): the
    caller cannot do anything about it, and the exception text (SQL internals)
    is logged, never returned. The query runs inside a savepoint of the
    caller's transaction, so a failure does not abort it (see
    :func:`_statement_scope`).
    """
    try:
        async with _statement_scope(session):
            async with query_budget(session, query_timeout_ms()):
                result = await session.execute(statement, params)
    except UNAVAILABLE_ERRORS as exc:
        logger.exception("Referentiel query '%s' failed", operation)
        raise ReferentielUnavailableError(operation) from exc
    return [dict(row) for row in result.mappings()]


async def _fetch_scalar(
    session: AsyncSession,
    statement: Any,
    params: dict[str, Any],
    *,
    operation: str,
) -> Any:
    """Run a query and return its single scalar (same error mapping)."""
    try:
        async with _statement_scope(session):
            async with query_budget(session, query_timeout_ms()):
                result = await session.execute(statement, params)
                return result.scalar()
    except UNAVAILABLE_ERRORS as exc:
        logger.exception("Referentiel query '%s' failed", operation)
        raise ReferentielUnavailableError(operation) from exc


# --------------------------------------------------------------------------- #
# Public queries
# --------------------------------------------------------------------------- #


async def fetch_rnb_rows(
    session: AsyncSession, rnb_ids: list[str]
) -> list[dict[str, Any]]:
    """RNB buildings by id, in the shape the RNB endpoint returns.

    No chunking: the whole list travels as one array parameter, so a request
    for more than 100 ids is not capped by a page size.
    """
    return await _fetch_all(
        session,
        FETCH_RNB,
        {"rnb_ids": sorted(set(rnb_ids))},
        operation="fetch_rnb",
    )


async def fetch_adresse_rows(
    session: AsyncSession, cle_interop_bans: list[str]
) -> list[dict[str, Any]]:
    """BAN addresses by interoperability key; unknown keys are absent."""
    return await _fetch_all(
        session,
        FETCH_ADRESSE,
        {"cle_interop_bans": sorted(set(cle_interop_bans))},
        operation="fetch_adresse",
    )


async def fetch_parcelle_rows(
    session: AsyncSession, references: list[str]
) -> list[dict[str, Any]]:
    """Cadastral parcels by reference; unknown references are absent."""
    return await _fetch_all(
        session,
        FETCH_PARCELLE,
        {"references": sorted(set(references))},
        operation="fetch_parcelle",
    )


async def fetch_linked_address_rows(
    session: AsyncSession, rnb_ids: list[str], geom: BaseGeometry
) -> list[dict[str, Any]]:
    """Addresses linked to the given RNB buildings (tier 1 suggestions)."""
    if not rnb_ids:
        return []
    return await _fetch_all(
        session,
        LINKED_ADDRESSES,
        {"rnb_ids": sorted(set(rnb_ids)), "geom": geometry_param(geom)},
        operation="linked_addresses",
    )


async def fetch_addresses_around_rows(
    session: AsyncSession,
    geom: BaseGeometry,
    rayon_m: int,
    limit: int,
    exclude_keys: list[str] | None,
) -> list[dict[str, Any]]:
    """Labelled addresses inside or near *geom* (tier 2 suggestions)."""
    return await _fetch_all(
        session,
        ADDRESSES_AROUND,
        {
            "geom": geometry_param(geom),
            "rayon_m": rayon_m,
            "limit": limit,
            "exclude_keys": list(exclude_keys) if exclude_keys else [],
        },
        operation="addresses_around",
    )


async def fetch_rnbs_for_emprise_rows(
    session: AsyncSession,
    geom: BaseGeometry,
    ratio: float,
    limit: int,
) -> list[dict[str, Any]]:
    """RNB buildings whose footprint lies at least *ratio* inside *geom*."""
    return await _fetch_all(
        session,
        RNBS_FOR_EMPRISE,
        {"geom": geometry_param(geom), "ratio": ratio, "limit": limit},
        operation="rnbs_for_emprise",
    )


async def referentiel_has_data(session: AsyncSession) -> bool:
    """Whether the ``referentiel_rnb`` table holds at least one row.

    Used by the health probe of that table: it must be readable and not empty,
    but no specific building is required — a sample dataset holds none.
    """
    return bool(await _fetch_scalar(session, HAS_RNB, {}, operation="has_rnb"))


async def referentiel_adresse_has_data(session: AsyncSession) -> bool:
    """Whether ``referentiel_adresse`` holds at least one row (health probe)."""
    return bool(await _fetch_scalar(session, HAS_ADRESSE, {}, operation="has_adresse"))


async def referentiel_tables_loaded(session: AsyncSession) -> dict[str, bool]:
    """Which of the three referentiel tables hold at least one row.

    The startup guard asks about all of them in one round trip: a process that
    reads the referentiel needs the three of them. An empty
    ``referentiel_parcelle``, for instance, boots happily and then answers 422
    to every site creation.

    Returns:
        One entry per table, keyed by the table name without its
        ``referentiel_`` prefix (``rnb``, ``adresse``, ``parcelle``).
    """
    rows = await _fetch_all(session, HAS_TABLES, {}, operation="has_tables")
    loaded = rows[0] if rows else {}
    # A missing row would mean the statement answered nothing, which no
    # ``EXISTS`` query does: report every table as empty rather than let the
    # guard pass on a dataset it could not check.
    return {table: bool(loaded.get(table)) for table in ("rnb", "adresse", "parcelle")}
