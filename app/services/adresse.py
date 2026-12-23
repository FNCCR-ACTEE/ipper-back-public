"""Service for managing addresses with lazy-loading from the referentiel.

Two writing paths feed the ``adresse`` table:

- lazy loading (``get_or_create_adresse`` / ``get_or_create_adresses_bulk``)
  when sites/bâtiments are created or updated;
- the scheduled referential sync (``sync_adresses``) which refreshes every
  referenced address from the ``referentiel_adresse`` table and prunes rows
  that are no longer referenced by any site or bâtiment (after a grace
  period).
"""

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

from geoalchemy2 import WKBElement, WKTElement
from geoalchemy2.shape import to_shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import (
    Column,
    MetaData,
    String,
    Table,
    delete,
    exists,
    func,
    select,
    text,
    union,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_rnb_referentiel_settings
from app.exceptions.adresse import AdresseNotFoundError
from app.exceptions.base import Loc
from app.models import Adresse, ArmoireEclairage, Batiment, Site
from app.schemas.adresse import AdresseCreate
from app.schemas.geojson import Point as GeoJSONPoint
from app.services.referentiel import (
    MAX_IDS_PER_QUERY,
    chunk_list,
    fetch_adresses_data,
)


logger = logging.getLogger(__name__)

#: PostgreSQL's extended-query protocol (used by psycopg) caps the number of
#: bind parameters per statement at 65535. Every ``IN (keys)`` lookup over
#: ``cle_interop_ban`` is therefore chunked well below that limit: the
#: production dataset holds >200k referenced addresses, and a single
#: statement over all of them fails with
#: ``OperationalError: number of parameters must be between 0 and 65535``.
MAX_KEYS_PER_SELECT = 10_000

#: Temporary table holding the cleanup candidates during one sync run. It is
#: created as a session-scoped TEMP table by ``_delete_unreferenced_adresses``
#: (matching DDL, see the raw ``CREATE TEMP TABLE`` there); this Table object
#: is only used to build the DML statements against it.
_ADRESSE_SYNC_CANDIDATES = Table(
    "adresse_sync_candidates",
    MetaData(),
    Column("cle_interop_ban", String(30), primary_key=True),
)


def _parse_position_to_wkb(position_data: dict[str, Any] | None) -> WKBElement | None:
    """Parse a GeoJSON Point from the referentiel into a WKBElement.

    Args:
        position_data: GeoJSON Point dict with 'type' and 'coordinates', or None.

    Returns:
        WKBElement or None if position_data is None.
    """
    if position_data is None:
        return None
    point = GeoJSONPoint(
        type=position_data["type"], coordinates=position_data["coordinates"]
    )
    return point.as_wkb()


def _adresse_values_from_referentiel_data(
    addr_data: dict[str, Any],
) -> dict[str, Any]:
    """Build the column values of an Adresse row from raw referentiel data.

    Single source of truth for mapping referentiel rows to ``adresse``
    columns, shared by the lazy-loading and the scheduled sync paths.
    """
    return {
        "cle_interop_ban": addr_data["cle_interop_ban"],
        "numero": addr_data.get("numero"),
        "rep": addr_data.get("rep"),
        "nom_voie": addr_data["nom_voie"],
        "code_postal": addr_data["code_postal"],
        "code_insee": addr_data["code_insee"],
        "nom_commune": addr_data["nom_commune"],
        "nom_ld": addr_data.get("nom_ld"),
        "position": _parse_position_to_wkb(addr_data.get("position")),
    }


def _adresse_from_referentiel_data(addr_data: dict[str, Any]) -> Adresse:
    """Build a new (unsaved) Adresse from raw referentiel data."""
    return Adresse(**_adresse_values_from_referentiel_data(addr_data))


async def _select_adresses_by_keys(
    db: AsyncSession, cle_interop_bans: Collection[str]
) -> list[Adresse]:
    """Load adresse rows by cle_interop_ban, chunking the ``IN`` clause.

    A single ``IN (...)`` statement over the whole key set would exceed
    PostgreSQL's 65535 bind-parameters-per-statement limit on large
    datasets (see ``MAX_KEYS_PER_SELECT``).
    """
    adresses: list[Adresse] = []
    for chunk in chunk_list(list(cle_interop_bans), MAX_KEYS_PER_SELECT):
        result = await db.execute(
            select(Adresse).where(Adresse.cle_interop_ban.in_(chunk))
        )
        adresses.extend(result.scalars().all())
    return adresses


async def _fetch_adresse_from_referentiel(
    db: AsyncSession, cle_interop_ban: str, *, loc: Loc | None = None
) -> Adresse:
    """Fetch an address from the referentiel and create it in the local database.

    Args:
        db: Database session
        cle_interop_ban: BAN interoperability key to look up
        loc: Payload location of the key, reported in the 422 error

    Returns:
        The newly created Adresse object

    Raises:
        AdresseNotFoundError: If the referentiel has no data for this key
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    adresses_data = await fetch_adresses_data(
        cle_interop_bans={cle_interop_ban},
        session=db,
    )

    if cle_interop_ban not in adresses_data:
        raise AdresseNotFoundError(cle_interop_ban, loc=loc)

    new_adresse = _adresse_from_referentiel_data(adresses_data[cle_interop_ban])

    db.add(new_adresse)
    await db.flush()

    logger.info("Address '%s' imported from the referentiel", cle_interop_ban)

    return new_adresse


def apply_single_adresse_type(data: dict) -> None:
    """
    Keep a single address type active in a site/batiment update payload.

    Saving a BAN address clears the manual one, and saving a manual address
    clears the BAN one. A manual address also clears the import address: it
    is how the user reconfirms an imported address BAN did not recognize.
    Must run before ``capture_changes`` so the cleared fields are audited too.

    Args:
        data: Update data, with ``adresse_principale`` already resolved into
            ``adresse_principale_id``. Modified in place.
    """
    if data.get("adresse_principale_id") is not None:
        data["adresse_manuelle"] = None
    elif data.get("adresse_manuelle") is not None:
        data["adresse_principale_id"] = None
        data["adresse_label_import"] = None
        data["code_postal_import"] = None
        data["nom_commune_import"] = None


async def get_or_create_adresse(
    db: AsyncSession, adresse_input: str | AdresseCreate, *, loc: Loc | None = None
) -> Adresse:
    """Get or create address from a cle_interop_ban or full AdresseCreate object.

    - If ``adresse_input`` is a ``str`` (cle_interop_ban):
        1. Look up in local database.
        2. If found → return it.
        3. If not found → fetch from the referentiel and create locally.
        4. If the referentiel returns nothing → AdresseNotFoundError.

    - If ``adresse_input`` is an ``AdresseCreate`` object (legacy):
        1. Look up by ``cle_interop_ban`` in local database.
        2. If found → return it.
        3. If not found → create from the provided data.

    Args:
        db: Database session
        adresse_input: cle_interop_ban (str) or AdresseCreate object
        loc: Payload location of the key, reported in the 422 error

    Returns:
        Adresse object

    Raises:
        AdresseNotFoundError: If the cle_interop_ban doesn't exist locally
            AND is not found in the referentiel
        ReferentielUnavailableError: The referentiel tables are unavailable
    """
    # --- Case 1: Simple cle_interop_ban string ---
    if isinstance(adresse_input, str):
        # Try local database first
        stmt = select(Adresse).where(Adresse.cle_interop_ban == adresse_input)
        result = await db.execute(stmt)
        adresse = result.scalars().first()

        if adresse is not None:
            return adresse

        # Not found locally → fetch from the referentiel
        return await _fetch_adresse_from_referentiel(db, adresse_input, loc=loc)

    # --- Case 2: Full AdresseCreate object (legacy) ---
    # Check if address already exists
    stmt = select(Adresse).where(
        Adresse.cle_interop_ban == adresse_input.cle_interop_ban
    )
    result = await db.execute(stmt)
    existing = result.scalars().first()

    if existing is not None:
        return existing

    # Create new address from the provided data
    new_adresse = Adresse(
        cle_interop_ban=adresse_input.cle_interop_ban,
        numero=adresse_input.numero,
        rep=adresse_input.rep,
        nom_voie=adresse_input.nom_voie,
        code_postal=adresse_input.code_postal,
        code_insee=adresse_input.code_insee,
        nom_commune=adresse_input.nom_commune,
        position=adresse_input.position.as_wkb(),
    )

    db.add(new_adresse)
    await db.flush()

    return new_adresse


async def get_or_create_adresses_bulk(
    db: AsyncSession, cle_interop_bans: set[str]
) -> dict[str, Adresse]:
    """Get or create multiple addresses in bulk.

    - First, queries the local database for all given cle_interop_ban values.
    - For the missing ones, fetches them from the referentiel (one query).
    - Creates all new addresses in the database.

    This avoids the N+1 request problem when importing many addresses at once
    (e.g., during site import).

    Args:
        db: Database session.
        cle_interop_bans: Set of cle_interop_ban values to resolve.

    Returns:
        Dict mapping cle_interop_ban → Adresse for all requested keys.
        If an address cannot be resolved (not in local DB and not found
        in the referentiel), it is omitted from the result dict.

    Raises:
        ReferentielUnavailableError: The referentiel tables are unavailable.
    """
    if not cle_interop_bans:
        return {}

    result: dict[str, Adresse] = {}

    # 1. Query local database for all keys (chunked: see _select_adresses_by_keys)
    existing = await _select_adresses_by_keys(db, cle_interop_bans)

    for adresse in existing:
        result[adresse.cle_interop_ban] = adresse

    # 2. Determine which keys are missing
    found_keys = {a.cle_interop_ban for a in existing}
    missing_keys = cle_interop_bans - found_keys

    if not missing_keys:
        return result

    # 3. Fetch missing addresses from the referentiel in bulk
    try:
        adresses_data = await fetch_adresses_data(
            cle_interop_bans=missing_keys,
            session=db,
        )
    except Exception:
        logger.warning(
            "Failed to fetch %d addresses from the referentiel in bulk",
            len(missing_keys),
        )
        raise

    # 4. Create new Adresse records for each returned address
    for cle_interop_ban, addr_data in adresses_data.items():
        new_adresse = _adresse_from_referentiel_data(addr_data)
        db.add(new_adresse)
        result[cle_interop_ban] = new_adresse

    await db.flush()

    # Log any keys the referentiel does not know
    still_missing = missing_keys - set(adresses_data.keys())
    if still_missing:
        logger.warning(
            "Addresses not found in the referentiel: %s",
            ", ".join(sorted(still_missing)),
        )

    return result


# ---------------------------------------------------------------------------
# Scheduled referential synchronization
# ---------------------------------------------------------------------------


def _referenced_adresse_keys():
    """Distinct cle_interop_ban values referenced by a site, a bâtiment or a
    public lighting armoire, as a ``UNION`` of one-column selects named
    ``adresse_principale_id``.

    Single source of truth of the sync (refresh) and of the cleanup (never
    delete a referenced row): a referencing table missing here would make the
    cleanup try to delete addresses still in use and fail on the RESTRICT FK.
    """
    return union(
        *(
            select(model.adresse_principale_id).where(
                model.adresse_principale_id.isnot(None)
            )
            for model in (Site, Batiment, ArmoireEclairage)
        )
    )


async def _get_referenced_cle_interop_bans(db: AsyncSession) -> list[str]:
    """Return the distinct cle_interop_ban values referenced by sites, bâtiments
    and public lighting armoires."""
    stmt = _referenced_adresse_keys()
    result = await db.execute(stmt)
    return list(result.scalars())


async def _fetch_adresses(
    db: AsyncSession, chunks: list[list[str]]
) -> dict[str, dict[str, Any]]:
    """Fetch address data chunk by chunk, on the sync's own session.

    The chunks are awaited one by one: the reads share the sync's session,
    which must never be used concurrently (SQLAlchemy would raise) and must not
    outlive an exception. A failure is not per chunk either — a broken database
    breaks every chunk — so it propagates to the caller instead of being
    counted.

    Returns:
        Merged address data (cle_interop_ban → referentiel payload).
    """
    merged: dict[str, dict[str, Any]] = {}
    for chunk in chunks:
        merged.update(
            await fetch_adresses_data(cle_interop_bans=set(chunk), session=db)
        )
    return merged


#: Two positions closer than this are the same point: about a micrometre, in
#: degrees. Far below any real move of an address, and far above the noise of
#: the round trip (the referentiel prints 15 decimals, ~1e-15 degree), so a
#: coordinate printed with 10 decimals instead of 15 already counts as a change
#: — and the 9 decimals of a default ``ST_AsGeoJSON`` are well past it.
POSITION_TOLERANCE_DEG = 1e-11


def _position_shape(position: Any) -> BaseGeometry:
    """Shapely geometry of a position, in any of the forms it is held in.

    A row read from the database carries a ``WKBElement`` (PostGIS hands it
    back as EWKB, SRID included); a position set earlier in the same session is
    still the value it was given — a WKT string, as the GeoJSON schema accepts.
    """
    if isinstance(position, BaseGeometry):
        return position
    if isinstance(position, str):
        return to_shape(WKTElement(position, extended=position.startswith("SRID=")))
    return to_shape(position)


def _position_differs(existing_position: Any, new_position: Any) -> bool:
    """Compare a stored position with the freshly parsed referentiel one.

    The two geometries are compared by their coordinates, never by their
    serialisation: the stored one comes back from PostGIS as EWKB (it carries
    the SRID), the fresh one is built by shapely as plain WKB, and the
    referentiel hands its coordinates over as text. The bytes never match — the
    points do — and comparing them would rewrite every referenced address on
    every sync.

    When the referentiel provides no position, the local one is kept (the sync
    upsert uses ``coalesce``), so that never counts as a change.
    """
    if new_position is None:
        return False
    if existing_position is None:
        return True
    return not _position_shape(existing_position).equals_exact(
        _position_shape(new_position), POSITION_TOLERANCE_DEG
    )


_SCALAR_FIELDS = (
    "numero",
    "rep",
    "nom_voie",
    "code_postal",
    "code_insee",
    "nom_commune",
    "nom_ld",
)


def _referentiel_data_differs(existing: Adresse, values: dict[str, Any]) -> bool:
    """Return True if the referentiel data differs from the stored row."""
    for field in _SCALAR_FIELDS:
        if getattr(existing, field) != values[field]:
            return True
    return _position_differs(existing.position, values["position"])


def _build_upsert_stmt(rows: list[dict[str, Any]]):
    """Build a bulk upsert statement for a list of address value dicts.

    ``position`` is coalesced so a referentiel row without a position doesn't
    wipe a locally stored geometry. ``updated_at`` is bumped on every actual
    upsert: for referenced rows it records the last sync, for rows that later
    become unreferenced it anchors the cleanup grace period.
    """
    stmt = pg_insert(Adresse).values(rows)
    return stmt.on_conflict_do_update(
        index_elements=["cle_interop_ban"],
        set_={
            "numero": stmt.excluded.numero,
            "rep": stmt.excluded.rep,
            "nom_voie": stmt.excluded.nom_voie,
            "code_postal": stmt.excluded.code_postal,
            "code_insee": stmt.excluded.code_insee,
            "nom_commune": stmt.excluded.nom_commune,
            "nom_ld": stmt.excluded.nom_ld,
            "position": func.coalesce(stmt.excluded.position, Adresse.position),
            "updated_at": func.now(),
        },
    )


async def _upsert_adresses(
    db: AsyncSession, adresses_data: dict[str, dict[str, Any]]
) -> tuple[int, int, int]:
    """Upsert fetched address data, skipping rows that are already up to date.

    Returns:
        Tuple of (inserted, updated, unchanged) counts. Doesn't commit.
    """
    if not adresses_data:
        return 0, 0, 0

    keys = list(adresses_data)
    existing_by_key: dict[str, Adresse] = {
        adresse.cle_interop_ban: adresse
        for adresse in await _select_adresses_by_keys(db, keys)
    }

    rows_to_upsert: list[dict[str, Any]] = []
    inserted = 0
    unchanged = 0
    for key in keys:
        values = _adresse_values_from_referentiel_data(adresses_data[key])
        current = existing_by_key.get(key)
        if current is None:
            rows_to_upsert.append(values)
            inserted += 1
        elif _referentiel_data_differs(current, values):
            rows_to_upsert.append(values)
        else:
            unchanged += 1

    # Chunk the upserts to bound the statement size (a few hundred rows max).
    for batch in chunk_list(rows_to_upsert, 500):
        await db.execute(_build_upsert_stmt(batch))

    updated = len(rows_to_upsert) - inserted
    return inserted, updated, unchanged


async def _remove_referenced_candidates(db: AsyncSession) -> int:
    """Drop candidates that became referenced again (FK-race recovery)."""
    referenced = _referenced_adresse_keys().subquery("referenced")

    stmt = delete(_ADRESSE_SYNC_CANDIDATES).where(
        _ADRESSE_SYNC_CANDIDATES.c.cle_interop_ban.in_(
            select(referenced.c.adresse_principale_id)
        )
    )
    result = await db.execute(stmt)
    await db.commit()
    return getattr(result, "rowcount", 0) or 0


async def _delete_unreferenced_adresses(
    db: AsyncSession, grace_days: int, batch_size: int
) -> int:
    """Delete adresse rows that are neither referenced nor recently synced.

    Strategy (scales to millions of unreferenced rows):
    1. Collect the candidate keys in a single scan into a session-scoped
       temporary table (``updated_at`` older than the grace period AND not
       referenced by a site, a bâtiment or an armoire).
    2. Delete from ``adresse`` in ordered batches by primary key, one
       transaction per batch.
    3. If a batch hits a foreign-key violation (a candidate got referenced by
       a concurrent transaction between the scan and the delete), roll back,
       drop the now-referenced candidates from the temp table and retry.

    Commits per batch; returns the total number of deleted rows.
    """
    # The per-batch delete binds one parameter per key: never allow a
    # misconfigured batch size to exceed PostgreSQL's statement limit.
    batch_size = min(batch_size, MAX_KEYS_PER_SELECT)
    cutoff = datetime.now(UTC) - timedelta(days=grace_days)

    # (Re)create the temp candidates table (matching _ADRESSE_SYNC_CANDIDATES).
    await db.execute(text("DROP TABLE IF EXISTS adresse_sync_candidates"))
    await db.execute(
        text(
            "CREATE TEMP TABLE adresse_sync_candidates ("
            "cle_interop_ban varchar(30) PRIMARY KEY"
            ") ON COMMIT PRESERVE ROWS"
        )
    )

    referenced = _referenced_adresse_keys().subquery("referenced")

    not_referenced = ~exists(
        select(1)
        .select_from(referenced)
        .where(referenced.c.adresse_principale_id == Adresse.cle_interop_ban)
    )

    insert_stmt = _ADRESSE_SYNC_CANDIDATES.insert().from_select(
        [_ADRESSE_SYNC_CANDIDATES.c.cle_interop_ban],
        select(Adresse.cle_interop_ban).where(
            Adresse.updated_at < cutoff,
            not_referenced,
        ),
    )
    await db.execute(insert_stmt)
    await db.commit()

    total_deleted = 0
    last_key: str | None = None

    while True:
        try:
            batch_stmt = (
                select(_ADRESSE_SYNC_CANDIDATES.c.cle_interop_ban)
                .order_by(_ADRESSE_SYNC_CANDIDATES.c.cle_interop_ban)
                .limit(batch_size)
            )
            if last_key is not None:
                batch_stmt = batch_stmt.where(
                    _ADRESSE_SYNC_CANDIDATES.c.cle_interop_ban > last_key
                )
            batch_keys = (await db.execute(batch_stmt)).scalars().all()

            if not batch_keys:
                await db.commit()
                break

            delete_stmt = delete(Adresse).where(Adresse.cle_interop_ban.in_(batch_keys))
            await db.execute(delete_stmt)
            await db.commit()

            total_deleted += len(batch_keys)
            last_key = batch_keys[-1]
            if total_deleted % 100_000 < len(batch_keys):
                logger.info(
                    "Adresse cleanup progress: %d rows deleted so far", total_deleted
                )
        except IntegrityError:
            # A candidate got referenced by a concurrent transaction between
            # the candidate scan and this batch: roll back the aborted batch,
            # drop the now-referenced keys from the candidates and retry the
            # same window. If nothing was removable, the violation is not a
            # race — let it surface.
            await db.rollback()
            removed = await _remove_referenced_candidates(db)
            if removed == 0:
                raise
            logger.warning(
                "Adresse cleanup: %d candidate(s) became referenced, retrying",
                removed,
            )

    await db.execute(text("DROP TABLE IF EXISTS adresse_sync_candidates"))
    await db.commit()
    return total_deleted


async def sync_adresses(db: AsyncSession) -> dict[str, int]:
    """Synchronize the local ``adresse`` table with the referentiel.

    1. Collect every cle_interop_ban referenced by ``site``/``batiment``/
       ``armoire_eclairage``.
    2. Fetch them from the referentiel (chunked, a few sequential queries) and
       upsert them (insert missing rows, update changed ones, skip unchanged
       ones).
    3. Prune rows that are no longer referenced by any table and whose
       ``updated_at`` is older than the configured grace period.

    Commits internally (worker task / admin runner only manage the session
    lifecycle). Returns a stats dict recorded in the ``admin_task_run`` row
    for manual runs.
    """
    settings = get_rnb_referentiel_settings()

    referenced_keys = await _get_referenced_cle_interop_bans(db)

    # Keys per query: one array parameter per round trip.
    chunks = chunk_list(sorted(referenced_keys), MAX_IDS_PER_QUERY)
    adresses_data = await _fetch_adresses(db, chunks)

    inserted, updated, unchanged = await _upsert_adresses(db, adresses_data)
    await db.commit()

    deleted = await _delete_unreferenced_adresses(
        db,
        grace_days=settings.adresse_sync_cleanup_grace_days,
        batch_size=settings.adresse_sync_cleanup_batch_size,
    )

    missing_from_referentiel = len(set(referenced_keys) - set(adresses_data.keys()))

    result = {
        "referenced_total": len(referenced_keys),
        "fetched": len(adresses_data),
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "missing_from_referentiel": missing_from_referentiel,
        "deleted_unreferenced": deleted,
    }
    logger.info("Adresse sync finished: %s", result)
    return result
