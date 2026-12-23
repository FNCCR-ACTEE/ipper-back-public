"""Synchronize ``referentiel_adresse`` from the BAN file merged with the BDNB.

``referentiel_adresse`` holds the merge of the BAN national file with the BDNB
``adresse`` table (``referentiel_adresse_bdnb``). Two passes write it:

- :func:`sync_referentiel_adresse` is the incremental one: it reads the BAN
  file, merges it with the BDNB table and writes to ``referentiel_adresse`` only
  what the merge changed, in short batches;
- :func:`bootstrap_referentiel_adresse` is the State-0 load of an environment
  that has no address table yet: it builds the whole table in a shadow schema
  and swaps it into ``public``.

Both cut the three streams — the BAN rows, the BDNB rows and the current rows —
into the same 64 hash buckets (:mod:`app.services.adresse_bucket`), so a bucket
of the national dataset fits in memory and a key always meets its counterparts:
one bucket at a time is merged and diffed, and its inputs are unlinked as soon
as its diff is spooled.

The work runs in worker threads on its own connections (``asyncio.to_thread``):
a pass takes minutes of parsing and merging, the event loop serves the API, and
the pooled connection of the session must stay free meanwhile. Only the write
is done on the session, one batch per transaction, so a statement never holds a
lock longer than a few milliseconds.

Nothing is written before the circuit breakers have run: an environment whose
table is far smaller than the national dataset (a sample), a BAN file under the
row floor, a merge that would delete more than a share of the table. A dry run
stops right before the write and is not a watermark: it leaves the last one in
place, so the next run still skips the sources that were already merged.
"""

import asyncio
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
import logging
from pathlib import Path
import tempfile
from typing import Any

import httpx
import polars as pl
from psycopg import Connection, sql
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import (
    RnbReferentielSettings,
    get_postgres_settings,
    get_rnb_referentiel_settings,
)
from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncEnvironmentError,
)
from app.models.referentiel.adresse import ReferentielAdresse
from app.models.referentiel.adresse_bdnb import ReferentielAdresseBdnb
from app.services import (
    ban_adresse,
    bdnb_adresse,
    referentiel_load,
)
from app.services.admin_task import latest_succeeded_result
from app.services.adresse_bucket import (
    BUCKET_COUNT,
    BUCKET_SCHEMA,
    bucket_parts,
    read_bucket,
    write_bucket_parts,
)
from app.services.ban_adresse import BanCounts, BucketDiff
from app.services.referentiel_sample import open_connection
from app.services.referentiel_write_repository import ReferentielWriteRepository
from app.worker.tasks.adresse_sync import (
    adresse_cache_refresh_succeeded,
    defer_sync_adresses,
)


logger = logging.getLogger(__name__)

#: Name of the admin task this pass is the body of: the ``admin_task_run`` rows
#: carrying it are also the watermark of the last merged BAN file.
TASK_NAME = "sync_referentiel_adresse"

#: Name the write port knows ``referentiel_adresse`` by: the data team's own.
WRITE_TABLE = "adresse"

#: Shadow schema the bootstrap builds the table in before the swap. Only a
#: ``referentiel_*`` schema may be dropped (``check_work_schema``).
WORK_SCHEMA = "referentiel_adresse_load"

#: Name of the table inside the shadow schema; it takes its final name when it
#: moves to ``public``.
SHADOW_TABLE = "adresse"

TABLE_NAME = ReferentielAdresse.__tablename__

TABLE_COLUMNS = [column.name for column in ReferentielAdresse.__table__.columns]

PRIMARY_KEY_NAME = ReferentielAdresse.__table__.primary_key.name

PRIMARY_KEY_COLUMN = next(iter(ReferentielAdresse.__table__.primary_key.columns)).name

#: The GiST index the migration declares on ``position``: GeoAlchemy2 names it
#: ``idx_{table}_{column}``, and ``alembic check`` compares it.
GIST_INDEX_NAME = "idx_referentiel_adresse_position"

#: Prefixes of the bucket parts a pass writes into its work directory.
BDNB_PREFIX = "bdnb_raw"
CURRENT_PREFIX = "cur_raw"
MERGED_PREFIX = "merged"
UPSERT_PREFIX = "diff_upserts"
DELETE_PREFIX = "diff_deletes"

#: The two source tables, read through a server-side cursor.
BDNB_QUERY = (
    "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
    f" nom_commune, nom_ld, lon, lat FROM public.{ReferentielAdresseBdnb.__tablename__}"
)
CURRENT_QUERY = (
    "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
    " nom_commune, nom_ld, ST_X(position) AS lon, ST_Y(position) AS lat"
    f" FROM public.{TABLE_NAME}"
)

REQUEST_TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)

#: Bytes pulled from the HTTP stream at a time.
DOWNLOAD_CHUNK_BYTES = 1 << 16

#: Rows a server-side cursor hands over per round trip: the size of the bucket
#: parts the BAN stream writes, so the two extractions fill the same shapes.
ITERSIZE = 250_000


@dataclass(frozen=True)
class BanSource:
    """What a HEAD on the BAN file says: the identity of the file to read."""

    url: str
    etag: str | None
    last_modified: str | None
    content_length: int | None


@dataclass
class SyncCounts:
    """What a pass read, merged and changed."""

    ban_rows_read: int = 0
    ban_rows_valid: int = 0
    ban_rows_rejected: int = 0
    ban_duplicates_dropped: int = 0
    bdnb_rows: int = 0
    current_rows: int = 0
    merged_rows: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0


# ---------------------------------------------------------------------------
# Source — what to download, and whether it moved
# ---------------------------------------------------------------------------


def probe_ban_source(
    *, url: str | None = None, transport: httpx.BaseTransport | None = None
) -> BanSource:
    """Resolve the BAN file to read and HEAD it.

    The URL is the one given, or the ``BAN_SYNC_URL`` setting. Its identity is
    the pair (URL asked for, ETag): the fetch follows redirects, but the
    comparison is made on the URL asked for, which stays stable across runs
    where the storage backend's own URLs do not.
    """
    settings = get_rnb_referentiel_settings()
    target = url or settings.ban_sync_url
    with httpx.Client(
        transport=transport, follow_redirects=True, timeout=REQUEST_TIMEOUT
    ) as client:
        response = client.head(target, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    length = response.headers.get("content-length")
    return BanSource(
        url=target,
        etag=response.headers.get("etag"),
        last_modified=response.headers.get("last-modified"),
        content_length=int(length) if length and length.isdigit() else None,
    )


def same_source(
    previous: dict[str, Any] | None, source: BanSource, bdnb_etag: str | None
) -> bool:
    """Whether a run already merged this BAN file with this BDNB millésime.

    The BDNB ETag is part of the fingerprint: a millésime loaded since the last
    run must be merged again even on a day the BAN file did not move. Without a
    BAN ETag there is nothing to compare, and the file is read again.

    A run that left the BDNB out — the ``--skip-bdnb`` bootstrap — merged no
    millésime at all: the next sync has one to merge, whatever the BAN file
    says.
    """
    if previous is None or source.etag is None or previous.get("bdnb_skipped"):
        return False
    return (
        previous.get("etag") == source.etag
        and previous.get("source_url") == source.url
        and previous.get("bdnb_etag") == bdnb_etag
    )


# ---------------------------------------------------------------------------
# Streaming — the BAN file, straight into its bucket parts
# ---------------------------------------------------------------------------


class _ByteCounter:
    """An iterator of byte chunks that counts what it hands out."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = chunks
        self.bytes_read = 0

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._chunks:
            self.bytes_read += len(chunk)
            yield chunk


def download_ban(
    url: str,
    workdir: Path,
    *,
    expected_bytes: int | None = None,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> BanCounts:
    """Stream the BAN file and write its rows as bucket parts.

    The compressed byte count is compared with the length the server announced:
    a transfer the server cut closes the stream without an error, and a file
    that happens to end on a member boundary would pass the gzip trailer check
    while missing every address past the cut.
    """
    with httpx.Client(
        transport=transport, follow_redirects=True, timeout=REQUEST_TIMEOUT
    ) as client:
        with client.stream("GET", url, timeout=REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            _notify(on_progress, f"reading {url}")
            # ``iter_raw``: the stream *is* the compressed file. Decoding a
            # Content-Encoding here would hand the gzip decoder a stream it
            # never compressed.
            chunks = _ByteCounter(response.iter_raw(DOWNLOAD_CHUNK_BYTES))
            counts = ban_adresse.partition_ban_gzip_stream(
                chunks, workdir, on_progress=on_progress
            )
    if expected_bytes is not None and chunks.bytes_read != expected_bytes:
        raise httpx.RemoteProtocolError(
            f"the BAN download ended after {chunks.bytes_read:,} of the"
            f" {expected_bytes:,} bytes the server announced"
        )
    return counts


# ---------------------------------------------------------------------------
# Buckets — the three streams, cut by key
# ---------------------------------------------------------------------------


def extract_buckets(
    database_url: str,
    workdir: Path,
    *,
    with_bdnb: bool = True,
    with_current: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[int, int]:
    """Cut the BDNB and current tables into bucket parts, and count their rows.

    The rows are read through a server-side cursor, so a table never travels
    whole to the process. Each stream is only read when asked for: the bootstrap
    has no current table to compare with, and may merge the BAN alone. Returns
    ``(bdnb_rows, current_rows)``.
    """
    with open_connection(database_url) as conn:
        bdnb_rows = (
            _extract(conn, BDNB_QUERY, workdir, BDNB_PREFIX, on_progress)
            if with_bdnb
            else 0
        )
        current_rows = (
            _extract(conn, CURRENT_QUERY, workdir, CURRENT_PREFIX, on_progress)
            if with_current
            else 0
        )
    return bdnb_rows, current_rows


def _extract(
    conn: Connection,
    query: str,
    workdir: Path,
    prefix: str,
    on_progress: Callable[[str], None] | None,
) -> int:
    """Stream one table into the bucket parts of its keys."""
    total = 0
    with conn.cursor(name=f"{prefix}_cursor") as cursor:
        cursor.execute(query)
        for part, batch in enumerate(_iter_batches(cursor)):
            frame = pl.DataFrame(batch, schema=BUCKET_SCHEMA, orient="row")
            total += frame.height
            write_bucket_parts(frame, workdir, prefix, part)
            _notify(on_progress, f"  {total:,} rows extracted into {prefix}")
    return total


def _iter_batches(cursor: Any) -> Iterator[list[tuple[Any, ...]]]:
    """The rows of a server-side cursor, a batch per round trip."""
    while batch := cursor.fetchmany(ITERSIZE):
        yield batch


# ---------------------------------------------------------------------------
# Merge and diff — one bucket at a time
# ---------------------------------------------------------------------------


def merge_and_diff_buckets(
    workdir: Path,
    counts: SyncCounts,
    *,
    tolerance_m: float,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Merge and diff every bucket, spooling what each one changes.

    The inputs of a bucket are unlinked as soon as its diff is on disk: the
    work directory holds the whole BDNB and current streams until the last
    bucket, and never the merged rows of more than one.
    """
    for bucket in range(BUCKET_COUNT):
        merged, dropped = _merge_bucket(workdir, bucket)
        current = read_bucket(workdir, CURRENT_PREFIX, bucket, BUCKET_SCHEMA)
        diff = ban_adresse.diff_merged_bucket(merged, current, tolerance_m)
        _write_diff(workdir, bucket, diff)
        counts.ban_duplicates_dropped += dropped
        counts.merged_rows += merged.height
        counts.inserted += diff.inserted
        counts.updated += diff.updated
        counts.unchanged += diff.unchanged
        counts.deleted += diff.deleted
        _drop_bucket_parts(
            workdir, bucket, ban_adresse.PART_PREFIX, BDNB_PREFIX, CURRENT_PREFIX
        )
        _notify(
            on_progress,
            f"  bucket {bucket + 1}/{BUCKET_COUNT}: {diff.inserted} inserted,"
            f" {diff.updated} updated, {diff.deleted} deleted",
        )


def merge_buckets(
    workdir: Path,
    counts: SyncCounts,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Merge every bucket and write the rows the bootstrap will copy.

    ``counts.merged_rows`` is how many addresses the merge holds, BAN and BDNB
    together: it is what the bootstrap copies, and the unique keys of the merge
    it is counted from are the primary key's.
    """
    for bucket in range(BUCKET_COUNT):
        merged, dropped = _merge_bucket(workdir, bucket)
        if merged.height:
            merged.write_parquet(_bucket_file(workdir, MERGED_PREFIX, bucket))
        counts.ban_duplicates_dropped += dropped
        counts.merged_rows += merged.height
        _drop_bucket_parts(workdir, bucket, ban_adresse.PART_PREFIX, BDNB_PREFIX)
        _notify(
            on_progress,
            f"  bucket {bucket + 1}/{BUCKET_COUNT}: {counts.merged_rows:,} rows",
        )


def _merge_bucket(workdir: Path, bucket: int) -> tuple[pl.DataFrame, int]:
    """The merged rows of one bucket, and the repeated BAN keys dropped."""
    ban_frames = [
        pl.read_parquet(path)
        for path in bucket_parts(workdir, ban_adresse.PART_PREFIX, bucket)
    ]
    bdnb = read_bucket(workdir, BDNB_PREFIX, bucket, BUCKET_SCHEMA)
    return ban_adresse.dedup_and_merge_bucket(ban_frames, bdnb)


def _write_diff(workdir: Path, bucket: int, diff: BucketDiff) -> None:
    """Spool the changes of one bucket, one part per kind."""
    if diff.upserts.height:
        diff.upserts.write_parquet(_bucket_file(workdir, UPSERT_PREFIX, bucket))
    if diff.deletes.height:
        diff.deletes.write_parquet(_bucket_file(workdir, DELETE_PREFIX, bucket))


def _bucket_file(workdir: Path, prefix: str, bucket: int) -> Path:
    return workdir / f"{prefix}_{bucket:02d}.parquet"


def _drop_bucket_parts(workdir: Path, bucket: int, *prefixes: str) -> None:
    """Unlink the part files of one bucket, for the prefixes given."""
    for prefix in prefixes:
        for path in bucket_parts(workdir, prefix, bucket):
            path.unlink()


# ---------------------------------------------------------------------------
# Writes — the diff, one short batch per transaction
# ---------------------------------------------------------------------------


async def apply_diff(
    session: AsyncSession,
    workdir: Path,
    *,
    batch_size: int,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Write the spooled diff to ``referentiel_adresse``, a batch at a time.

    Each batch is its own short transaction: a statement of a thousand rows
    holds its locks for a few milliseconds, where one transaction over every
    changed address would hold the table behind the API's spatial queries for
    the length of the pass. Deletes go first — they free the keys an insert
    could otherwise collide with.
    """
    repository = ReferentielWriteRepository(session)
    for path in sorted(workdir.glob(f"{DELETE_PREFIX}_*.parquet")):
        keys = await asyncio.to_thread(_delete_keys, path)
        for start in range(0, len(keys), batch_size):
            await repository.delete_rows(
                WRITE_TABLE, PRIMARY_KEY_COLUMN, keys[start : start + batch_size]
            )
            await session.commit()
        path.unlink()
    for path in sorted(workdir.glob(f"{UPSERT_PREFIX}_*.parquet")):
        frame = await asyncio.to_thread(pl.read_parquet, path)
        for start in range(0, frame.height, batch_size):
            # the frame is sliced: a bucket of changed rows is decoded a batch
            # at a time, never held whole as one list of rows
            await repository.upsert_rows(
                WRITE_TABLE, upsert_rows(frame.slice(start, batch_size))
            )
            await session.commit()
        _notify(on_progress, f"  {path.name} written")
        path.unlink()


def _delete_keys(path: Path) -> list[str]:
    """The keys to delete from one spooled part of the diff."""
    return pl.read_parquet(path)["cle_interop_ban"].to_list()


def upsert_rows(frame: pl.DataFrame) -> list[dict[str, Any]]:
    """The write-port rows of a frame of upserts (position as hex EWKB).

    The columns are the ones the ``adresse`` spec of the write port declares: the
    key and the eight writable columns. The position is built from the two
    coordinates only here — the merge compared them as numbers.
    """
    return [
        {
            "cle_interop_ban": row["cle_interop_ban"],
            "numero": row["numero"],
            "rep": row["rep"],
            "nom_voie": row["nom_voie"],
            "code_postal": row["code_postal"],
            "code_insee": row["code_insee"],
            "nom_commune": row["nom_commune"],
            "nom_ld": row["nom_ld"],
            "position": _position_hex(row["lon"], row["lat"]),
        }
        for row in frame.iter_rows(named=True)
    ]


def _position_hex(lon: float | None, lat: float | None) -> str | None:
    """The hex EWKB of a position, or ``None`` when the row has none."""
    if lon is None or lat is None:
        return None
    return ban_adresse.point_ewkb_hex(lon, lat)


async def _defer_adresse_cache_sync() -> dict[str, Any]:
    """Queue the application cache refresh on its shared locked task."""
    job_id, already_queued = await defer_sync_adresses()
    return {
        "job_id": job_id,
        "queued": not already_queued,
        "already_queued": already_queued,
    }


async def _cache_refresh_needed() -> bool:
    """Whether the latest cache attempt in the handoff chain has not succeeded."""
    return not await adresse_cache_refresh_succeeded()


async def _defer_cache_sync_after_write(
    write_error: BaseException | None,
) -> dict[str, Any] | None:
    """Hand off after a write without masking its original failure."""
    try:
        return await _defer_adresse_cache_sync()
    except Exception, asyncio.CancelledError:
        if write_error is None:
            raise
        logger.exception("Could not defer the cache refresh after the write failure")
        return None


async def _wait_for_operation(operation: asyncio.Task) -> None:
    """Wait for a shielded operation despite repeated caller cancellation."""
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if not operation.cancelled():
        error = operation.exception()
        if error is not None:
            logger.error("Operation failed while handling cancellation: %s", error)


# ---------------------------------------------------------------------------
# The incremental pass
# ---------------------------------------------------------------------------


async def sync_referentiel_adresse(
    session: AsyncSession,
    *,
    dry_run: bool = False,
    force: bool = False,
    allow_mass_delete: bool = False,
    url: str | None = None,
    min_rows: int | None = None,
    database_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Merge the BAN file with the BDNB table and apply the diff.

    The pass is a silent no-op when ``BAN_SYNC_ENABLED`` is false: the guard
    lives here, so a manual trigger cannot bypass it either.

    It is skipped as a whole when the BAN file (URL and ETag) and the BDNB
    millésime are the ones the last succeeded run merged. Returns the counters
    of the pass and the identity of what it merged, which the caller stores as
    the result of the task run — the next run's watermark. A dry run leaves that
    identity out: it changed nothing, so it is not a watermark, and the next
    run compares with the last run that merged something.

    A failure leaves the session as the driver left it: the caller rolls it back
    (the admin task runner does), then records the run or retries it.
    """
    settings = get_rnb_referentiel_settings()
    if not settings.ban_sync_enabled:
        logger.info("Address referentiel sync is disabled (BAN_SYNC_ENABLED=false)")
        return {"enabled": False, "dry_run": dry_run, "skipped_unchanged_etag": False}
    database_url = database_url or get_postgres_settings().database_url

    # Before anything is downloaded or loaded: an environment that runs on a
    # sample must not reach for the national file at all.
    _check_incremental_target(
        await _existing_rows(session, settings.ban_sync_min_existing_rows), settings
    )
    # A dry run writes nothing, the loading of the BDNB source included.
    bdnb_sync = None if dry_run else await _ensure_bdnb_source(session, settings)
    bdnb_etag = await _loaded_bdnb_etag(session)
    if bdnb_sync is not None:
        # the millésime this run just loaded is the one the merge reads, even
        # when the archive carries no ETag
        bdnb_etag = bdnb_sync.get("etag")
    previous = await latest_succeeded_result(session, TASK_NAME, with_identity=True)
    # The pooled connection goes back to the pool before the HEAD and the
    # worker threads: a transaction kept open would hold the tables' locks and
    # a slot of the pool while they work.
    await session.commit()
    source = await asyncio.to_thread(probe_ban_source, url=url, transport=transport)
    identity = {
        "source_url": source.url,
        "etag": source.etag,
        "last_modified": source.last_modified,
        "content_length": source.content_length,
        "bdnb_etag": bdnb_etag,
    }
    # A millésime this run just loaded has never been merged — the source table
    # was empty — and its archive may well carry no ETag to tell that from.
    if (
        not force
        and not dry_run
        and bdnb_sync is None
        and same_source(previous, source, bdnb_etag)
    ):
        result = {
            **identity,
            "enabled": True,
            "dry_run": dry_run,
            "skipped_unchanged_etag": True,
        }
        if await _cache_refresh_needed():
            result["adresse_cache_sync"] = await _defer_adresse_cache_sync()
        return result

    with tempfile.TemporaryDirectory(prefix="ipper_ban_sync_") as directory:
        workdir = Path(directory)
        counts = SyncCounts()
        counts.bdnb_rows, counts.current_rows = await asyncio.to_thread(
            extract_buckets, database_url, workdir, on_progress=on_progress
        )
        _check_bdnb_source(counts.bdnb_rows)
        ban_counts = await asyncio.to_thread(
            download_ban,
            source.url,
            workdir,
            expected_bytes=source.content_length,
            transport=transport,
            on_progress=on_progress,
        )
        counts.ban_rows_read = ban_counts.rows_read
        counts.ban_rows_valid = ban_counts.rows_valid
        counts.ban_rows_rejected = ban_counts.rows_rejected
        _check_ban_floor(
            counts.ban_rows_valid,
            settings.ban_sync_min_rows if min_rows is None else min_rows,
        )
        await asyncio.to_thread(
            merge_and_diff_buckets,
            workdir,
            counts,
            tolerance_m=settings.ban_sync_geometry_tolerance_m,
            on_progress=on_progress,
        )
        _check_mass_delete(
            counts,
            allow_mass_delete=allow_mass_delete,
            ratio=settings.ban_sync_max_delete_ratio,
        )
        if dry_run:
            return {
                "source_url": source.url,
                "enabled": True,
                "dry_run": True,
                "skipped_unchanged_etag": False,
                **_with_bdnb_sync(asdict(counts), bdnb_sync),
            }

        cache_sync: dict[str, Any] | None = None
        write_error: BaseException | None = None

        async def _apply_and_handoff() -> None:
            nonlocal cache_sync, write_error
            try:
                await apply_diff(
                    session,
                    workdir,
                    batch_size=settings.ban_sync_batch_size,
                    on_progress=on_progress,
                )
            except (Exception, asyncio.CancelledError) as exc:
                write_error = exc
                raise
            finally:
                changed = counts.inserted + counts.updated + counts.deleted > 0
                if (
                    write_error is not None
                    or force
                    or changed
                    or await _cache_refresh_needed()
                ):
                    # Batches may be committed: leave a refresh behind on failures.
                    cache_sync = await _defer_cache_sync_after_write(write_error)

        operation = asyncio.create_task(_apply_and_handoff())
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await _wait_for_operation(operation)
            raise

    result = {
        **identity,
        "enabled": True,
        "dry_run": False,
        "skipped_unchanged_etag": False,
        **_with_bdnb_sync(asdict(counts), bdnb_sync),
    }
    if cache_sync is not None:
        result["adresse_cache_sync"] = cache_sync
    return result


async def _ensure_bdnb_source(
    session: AsyncSession, settings: RnbReferentielSettings
) -> dict[str, Any] | None:
    """Load the BDNB source table when it is empty and its sync is enabled.

    A merge against an empty BDNB table would drop every BDNB-only address: the
    first run of an environment whose millésime was never loaded loads it
    first, rather than waiting for its own cron tick. The load is forced — the
    table is empty, so an ETag the last run left must not skip it.

    The read that tells the table is empty is the last thing this session does
    before the load: the swap drops the table on its own connection, and a
    transaction of ours holding the table's lock would make it give up.
    """
    if not settings.bdnb_sync_enabled:
        return None
    if await bdnb_adresse.bdnb_source_is_loaded(session):
        return None
    await session.commit()
    return await bdnb_adresse.sync_bdnb_adresse(session, force=True)


async def _loaded_bdnb_etag(session: AsyncSession) -> str | None:
    """The ETag of the BDNB archive the source table was loaded from.

    The BDNB sync leaves it on its own task run. A millésime the address sync
    loaded itself — its source table was empty and the BDNB sync is enabled —
    leaves no such row: the address sync's own result is then the only record
    of it, and it is what the next run compares with.
    """
    loaded = await latest_succeeded_result(
        session, bdnb_adresse.TASK_NAME, with_identity=True
    )
    if loaded is not None:
        return loaded.get("etag")
    merged = await latest_succeeded_result(session, TASK_NAME, with_identity=True)
    return merged.get("bdnb_etag") if merged is not None else None


async def _existing_rows(session: AsyncSession, floor: int) -> int:
    """How many addresses ``referentiel_adresse`` holds, without scanning it.

    ``pg_class.reltuples`` is what the planner knows of the table — accurate
    just after the ``ANALYZE`` a load runs, an estimate otherwise. An estimate
    under the floor is confirmed by an exact count, which is instant on the
    small table it describes; a table that was never analyzed reports -1 and
    takes the same path.

    The estimate can be stale — a table emptied since the last ``ANALYZE``
    still reports its old size — so this is a cheap refusal for an environment
    that runs on a sample, not a proof: the exact count is what the counters
    and the delete-ratio ceiling are computed from.
    """
    estimate = await session.scalar(
        text(
            "SELECT reltuples::bigint FROM pg_class"
            f" WHERE oid = 'public.{TABLE_NAME}'::regclass"
        )
    )
    if estimate is not None and estimate >= floor:
        return estimate
    counted = await session.execute(
        select(func.count()).select_from(ReferentielAdresse)
    )
    return counted.scalar_one()


def _with_bdnb_sync(
    result: dict[str, Any], bdnb_sync: dict[str, Any] | None
) -> dict[str, Any]:
    """Attach the BDNB load a run triggered to the counters, when there was one."""
    if bdnb_sync is None:
        return result
    return {**result, "bdnb_sync": bdnb_sync}


def _check_incremental_target(
    current_rows: int, settings: RnbReferentielSettings
) -> None:
    """Refuse an incremental pass on a table the size of a sample.

    Read before the download: an environment that runs on a few thousand
    addresses is not meant to hold the national dataset, and finding out after
    transferring the file would be too late.
    """
    if current_rows < settings.ban_sync_min_existing_rows:
        raise ReferentielSyncEnvironmentError(
            f"public.{TABLE_NAME} holds {current_rows:,} rows, under the"
            f" {settings.ban_sync_min_existing_rows:,} floor of an incremental"
            " sync: this environment runs on a sample, refusing to replace it"
        )


def _check_bdnb_source(rows: int) -> None:
    """Refuse a merge whose BDNB side holds nothing.

    ``referentiel_adresse`` holds the addresses of both datasets: merging the
    BAN alone would delete every address only the BDNB knows, and a share that
    small is exactly what a delete-ratio ceiling lets through. The millésime has
    to be loaded before a merge runs.
    """
    if rows == 0:
        raise ReferentielSyncCircuitBreakerError(
            f"public.{ReferentielAdresseBdnb.__tablename__} holds no address: the"
            f" merge would drop every BDNB-only address of public.{TABLE_NAME},"
            " the BDNB source has to be loaded first"
        )


def _check_ban_floor(rows_valid: int, min_rows: int, *, refusal: str = "") -> None:
    """Refuse a BAN file under the row floor, before anything is written.

    ``refusal`` tells what the pass was about to do with the file — the merge
    does it into the table, the bootstrap builds the table.
    """
    if rows_valid < min_rows:
        about = refusal or f"refusing to merge it into public.{TABLE_NAME}"
        raise ReferentielSyncCircuitBreakerError(
            f"the BAN file holds {rows_valid:,} valid addresses, under the"
            f" {min_rows:,} floor: {about}"
        )


def _check_mass_delete(
    counts: SyncCounts, *, allow_mass_delete: bool, ratio: float
) -> None:
    """Refuse a merge that would delete more than ``ratio`` of the table."""
    if allow_mass_delete:
        return
    if counts.deleted > counts.current_rows * ratio:
        raise ReferentielSyncCircuitBreakerError(
            f"the merge would delete {counts.deleted:,} of the"
            f" {counts.current_rows:,} addresses of public.{TABLE_NAME}, more"
            f" than the {ratio:.1%} allowed: nothing was written"
        )


# ---------------------------------------------------------------------------
# The State-0 bootstrap
# ---------------------------------------------------------------------------


async def bootstrap_referentiel_adresse(
    session: AsyncSession,
    *,
    url: str | None = None,
    min_rows: int | None = None,
    skip_bdnb: bool = False,
    force: bool = False,
    database_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Build ``referentiel_adresse`` from a BAN file and the BDNB table.

    The State-0 load of an environment that has no address table: the merged
    rows are copied into a shadow table — primary key, GiST index, comments —
    and swapped into ``public`` in one short transaction. A table that already
    holds rows is refused unless ``force``: a bootstrap is not a refresh.

    The BDNB millésime is loaded first when its sync is enabled and the source
    table is empty, so the merge is not a BAN-only one. The application's
    ``adresse`` cache refresh is deferred under its shared locks after the
    write phase, so the sites and buildings pointing at the dataset find their
    addresses without overlapping another cache run.

    The session is committed before the work starts and a failure leaves it as
    the driver left it: the caller rolls it back. The cache refresh is deferred
    even when the write fails, and the succeeded watermark is recorded only
    after that handoff.
    """
    settings = get_rnb_referentiel_settings()
    floor = settings.ban_sync_min_rows if min_rows is None else min_rows
    if floor < 1:
        raise ValueError(f"the floor of rows must be at least 1, got {floor}")
    await _refuse_populated_target(session, force=force)
    bdnb_sync = None if skip_bdnb else await _ensure_bdnb_source(session, settings)
    # A bootstrap that left the BDNB out merged the BAN alone: recording the
    # millésime the source table already holds would tell the next sync that
    # these addresses were merged, and it would skip them until the BAN file
    # moves.
    bdnb_etag = None if skip_bdnb else await _loaded_bdnb_etag(session)
    if bdnb_sync is not None:
        bdnb_etag = bdnb_sync.get("etag")
    await session.commit()
    source = await asyncio.to_thread(probe_ban_source, url=url, transport=transport)
    identity = {
        "source_url": source.url,
        "etag": source.etag,
        "last_modified": source.last_modified,
        "content_length": source.content_length,
        "bdnb_etag": bdnb_etag,
        "bdnb_skipped": skip_bdnb,
    }
    write_started = False

    def _mark_write_started() -> None:
        nonlocal write_started
        write_started = True

    cache_sync: dict[str, Any] | None = None
    write_error: BaseException | None = None

    async def _bootstrap_and_handoff() -> SyncCounts:
        nonlocal cache_sync, write_error
        try:
            return await asyncio.to_thread(
                _bootstrap,
                url=source.url,
                database_url=database_url or get_postgres_settings().database_url,
                floor=floor,
                expected_bytes=source.content_length,
                skip_bdnb=skip_bdnb,
                force=force,
                transport=transport,
                on_progress=on_progress,
                on_write_start=_mark_write_started,
            )
        except (Exception, asyncio.CancelledError) as exc:
            write_error = exc
            raise
        finally:
            if write_started:
                cache_sync = await _defer_cache_sync_after_write(write_error)

    operation = asyncio.create_task(_bootstrap_and_handoff())
    try:
        counts = await asyncio.shield(operation)
    except asyncio.CancelledError:
        await _wait_for_operation(operation)
        raise

    result = {
        **identity,
        "ban_rows_read": counts.ban_rows_read,
        "ban_rows_valid": counts.ban_rows_valid,
        "ban_rows_rejected": counts.ban_rows_rejected,
        "ban_duplicates_dropped": counts.ban_duplicates_dropped,
        "bdnb_rows": counts.bdnb_rows,
        "merged_rows": counts.merged_rows,
    }
    if cache_sync is not None:
        result["adresse_cache_sync"] = cache_sync
    return result


def _bootstrap(
    *,
    url: str,
    database_url: str,
    floor: int,
    expected_bytes: int | None,
    skip_bdnb: bool,
    force: bool,
    transport: httpx.BaseTransport | None,
    on_progress: Callable[[str], None] | None,
    on_write_start: Callable[[], None] | None = None,
) -> SyncCounts:
    """Download, merge, and swap the whole table into ``public``."""
    counts = SyncCounts()
    with tempfile.TemporaryDirectory(prefix="ipper_adresse_bootstrap_") as directory:
        workdir = Path(directory)
        with open_connection(database_url) as conn:
            _refuse_if_populated(conn, force=force)
        counts.bdnb_rows, _ = extract_buckets(
            database_url,
            workdir,
            with_bdnb=not skip_bdnb,
            with_current=False,
            on_progress=on_progress,
        )
        if not skip_bdnb:
            _check_bdnb_source(counts.bdnb_rows)
        ban_counts = download_ban(
            url,
            workdir,
            expected_bytes=expected_bytes,
            transport=transport,
            on_progress=on_progress,
        )
        counts.ban_rows_read = ban_counts.rows_read
        counts.ban_rows_valid = ban_counts.rows_valid
        counts.ban_rows_rejected = ban_counts.rows_rejected
        # The floor is on the BAN rows, the ones the file is expected to carry:
        # the BDNB alone brings millions of addresses of its own, and counting
        # them would let a truncated BAN file through.
        _check_ban_floor(
            counts.ban_rows_valid,
            floor,
            refusal=f"refusing to build public.{TABLE_NAME}",
        )
        merge_buckets(workdir, counts, on_progress=on_progress)
        _load_bootstrap(
            database_url,
            workdir,
            force=force,
            on_progress=on_progress,
            on_write_start=on_write_start,
        )
    return counts


async def _refuse_populated_target(session: AsyncSession, *, force: bool) -> None:
    """Refuse to bootstrap a table that already holds addresses.

    The earliest of the checks: it runs in the caller's session, before the
    BDNB millésime is loaded and the file downloaded. The worker thread checks
    the target again when it starts, once more before the shadow table is
    loaded, and a last time under the exclusive lock of the swap.
    """
    if force:
        return
    occupied = await session.scalar(
        text(f"SELECT EXISTS (SELECT 1 FROM public.{TABLE_NAME})")
    )
    if occupied:
        raise ReferentielSyncEnvironmentError(_populated_message())


def _refuse_if_populated(conn: Connection, *, force: bool) -> None:
    """Refuse to bootstrap a table that already holds addresses."""
    if force:
        return
    row = conn.execute(f"SELECT EXISTS (SELECT 1 FROM public.{TABLE_NAME})").fetchone()
    if row[0]:
        raise ReferentielSyncEnvironmentError(_populated_message())


def _populated_message() -> str:
    return (
        f"public.{TABLE_NAME} already holds addresses: the bootstrap loads an"
        " empty environment, its incremental sync is what refreshes a populated"
        " one"
    )


def _load_bootstrap(
    database_url: str,
    workdir: Path,
    *,
    force: bool,
    on_progress: Callable[[str], None] | None = None,
    on_write_start: Callable[[], None] | None = None,
) -> None:
    """Copy the merged buckets into a shadow table, then swap it into ``public``.

    The table is checked once more right here: rows written while the file
    downloaded and the buckets merged would be dropped by the swap.
    """
    with open_connection(database_url) as conn:
        _refuse_if_populated(conn, force=force)
        referentiel_load.create_shadow_table(
            conn,
            schema=WORK_SCHEMA,
            shadow_table=SHADOW_TABLE,
            like_table=TABLE_NAME,
        )
        _notify(on_progress, f"  copying into {WORK_SCHEMA}.{SHADOW_TABLE}")
        for bucket in range(BUCKET_COUNT):
            path = _bucket_file(workdir, MERGED_PREFIX, bucket)
            if not path.exists():
                continue
            referentiel_load.copy_rows(
                conn,
                schema=WORK_SCHEMA,
                table=SHADOW_TABLE,
                columns=TABLE_COLUMNS,
                rows=_table_rows(pl.read_parquet(path)),
            )
            path.unlink()
        conn.commit()
        referentiel_load.build_primary_key(
            conn,
            schema=WORK_SCHEMA,
            shadow_table=SHADOW_TABLE,
            name=PRIMARY_KEY_NAME,
            column=PRIMARY_KEY_COLUMN,
        )
        referentiel_load.build_gist_index(
            conn,
            schema=WORK_SCHEMA,
            shadow_table=SHADOW_TABLE,
            name=GIST_INDEX_NAME,
            column="position",
        )
        referentiel_load.apply_comments(
            conn,
            schema=WORK_SCHEMA,
            shadow_table=SHADOW_TABLE,
            model_table=ReferentielAdresse.__table__,
        )
        _notify(on_progress, f"  swapping into public.{TABLE_NAME}")
        if on_write_start is not None:
            on_write_start()
        _swap_into_public(conn, force=force)
        _notify(on_progress, f"  analyzing public.{TABLE_NAME}")
        referentiel_load.analyze_table(conn, table=TABLE_NAME)


def _swap_into_public(conn: Connection, *, force: bool) -> None:
    """Swap the shadow table into ``public``, the target held and checked again.

    The check made when the pass started is minutes old by now — a COPY, a
    primary key and a GiST index later. The exclusive lock is taken first, so
    what another writer committed meanwhile is either seen by this second check
    and refuses the swap, or waits until the swap has committed.
    """
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute(
            sql.SQL("LOCK TABLE public.{} IN ACCESS EXCLUSIVE MODE").format(
                sql.Identifier(TABLE_NAME)
            )
        )
        _refuse_if_populated(conn, force=force)
        referentiel_load.swap_shadow_table(
            conn, schema=WORK_SCHEMA, shadow_table=SHADOW_TABLE, table=TABLE_NAME
        )


def _table_rows(frame: pl.DataFrame) -> Iterator[tuple[object, ...]]:
    """The rows of a merged bucket, in the column order of the table."""
    for row in frame.iter_rows(named=True):
        position = _position_hex(row["lon"], row["lat"])
        yield tuple(
            position if name == "position" else row[name] for name in TABLE_COLUMNS
        )


def _notify(on_progress: Callable[[str], None] | None, message: str) -> None:
    if on_progress is not None:
        on_progress(message)
