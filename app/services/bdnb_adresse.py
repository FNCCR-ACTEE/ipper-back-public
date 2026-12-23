"""Load ``referentiel_adresse_bdnb`` from the BDNB open data archive.

The BDNB (Base de Données Nationale des Bâtiments) publishes, once a millésime,
one ``.tar.gz`` holding a CSV per table; the ``adresse.csv`` member is the
address table the BAN × BDNB merge reads. The France archive weighs ~37.2 GiB
compressed, of which ``adresse.csv`` is 3.7 GiB once decompressed (≈490 MiB on
the wire): the loader streams the archive, decompresses it on the fly, and
closes the HTTP stream as soon as the last byte of that member has been read —
the rest of the archive is never transferred.

Reading it costs one sequential pass:

1. :func:`iter_adresse_csv` yields the bytes of ``adresse.csv`` from whatever the
   URL streams (the archive, a ``.csv.gz``, a plain ``.csv``);
2. :func:`normalize_bdnb_frame` maps each chunk of lines to the ten columns of
   the table — empty cells to NULL, the BDNB column names to the BAN ones, the
   Lambert-93 points to WGS 84 — and drops the rows the table could not hold;
3. the rows are cut into the 64 hash buckets of
   :mod:`app.services.adresse_bucket` so a bucket of the national dataset fits
   in memory, and each bucket is deduplicated on its own: one row per
   interoperability key, chosen by :func:`deduplicate_bdnb_frame`;
4. the table is copied into a shadow schema, given its primary key and its
   comments, and swapped into ``public`` in one short transaction.

Nothing is written before the deduplicated row count is checked against the
floor of ``BDNB_SYNC_MIN_ROWS``: a truncated archive or a wrong dataset must
never replace the table.

The work runs in a worker thread (``asyncio.to_thread``): a pass takes minutes
of parsing and index building, and the event loop serves the API.
"""

import asyncio
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from functools import lru_cache
import logging
import math
from pathlib import Path
import re
import tarfile
import tempfile
from typing import Any
from urllib.parse import urlsplit, urlunsplit
import zlib

import httpx
import polars as pl
from psycopg import Connection, sql
from pyproj import Transformer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import CRS_LAMBERT_93, CRS_WGS_84
from app.core.settings import get_postgres_settings, get_rnb_referentiel_settings
from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncSourceError,
)
from app.models.referentiel.adresse_bdnb import ReferentielAdresseBdnb
from app.services import referentiel_load
from app.services.admin_task import latest_succeeded_result
from app.services.adresse_bucket import (
    BUCKET_COUNT,
    BUCKET_SCHEMA,
    bucket_parts,
    empty_to_null,
    parse_numero,
    write_bucket_parts,
)
from app.services.referentiel_csv import (
    check_header,
    check_parsed_ratio,
    detect_separator,
    gunzipped,
    header_names,
    iter_chunks,
    iter_lines,
    read_chunk,
)
from app.services.referentiel_sample import open_connection


logger = logging.getLogger(__name__)

#: Name of the admin task this loader is the body of: the ``admin_task_run``
#: rows carrying it are also the watermark of the last loaded millésime.
TASK_NAME = "sync_referentiel_adresse_bdnb"

#: Shadow schema the table is loaded into before the swap. Only a
#: ``referentiel_*`` schema may be dropped (``check_work_schema``).
WORK_SCHEMA = "referentiel_bdnb_load"

#: Name of the table inside the shadow schema; it takes its final name when it
#: moves to ``public``.
SHADOW_TABLE = "adresse_bdnb"

TABLE_NAME = ReferentielAdresseBdnb.__tablename__

TABLE_COLUMNS = [column.name for column in ReferentielAdresseBdnb.__table__.columns]

PRIMARY_KEY_NAME = ReferentielAdresseBdnb.__table__.primary_key.name

PRIMARY_KEY_COLUMN = next(
    iter(ReferentielAdresseBdnb.__table__.primary_key.columns)
).name

#: Length of ``referentiel_adresse_bdnb.cle_interop_ban``: a longer key could
#: not be written to the table, nor meet its BAN counterpart.
KEY_MAX_LENGTH = ReferentielAdresseBdnb.__table__.columns["cle_interop_ban"].type.length

#: Name of the ``adresse.csv`` member inside the archive (``./csv/adresse.csv``).
ADRESSE_MEMBER = "adresse.csv"

#: Prefix of the bucket parts a pass writes into the work directory, and the
#: name the messages give the file.
PART_PREFIX = "bdnb_raw"
SOURCE_LABEL = "the BDNB address file"

#: Columns of ``adresse.csv`` the loader reads. Every one of them is read as
#: text: ``numero`` is parsed afterwards and a numeric column would turn the
#: empty cells into NULL before the validity filter sees them.
READ_COLUMNS = (
    "cle_interop_adr",
    "numero",
    "rep",
    "type_voie",
    "nom_voie",
    "code_postal",
    "code_commune_insee",
    "libelle_commune",
    "geom_adresse",
)

READ_SCHEMA = {name: pl.String for name in READ_COLUMNS}

#: The France archive of one millésime, as data.gouv.fr names it.
FRANCE_ARCHIVE_RE = re.compile(
    r"open_data_millesime_(?P<version>[^/]+)_france_csv\.tar\.gz$"
)

#: A WKT point in the Lambert-93 projection the BDNB uses, and nothing else.
WKT_POINT_RE = r"^POINT\s*\(\s*([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s*\)$"

REQUEST_TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)

#: A ``HEAD`` the server refuses although it serves the file: the identity of
#: the archive is then unknown, and it is read without being compared.
REFUSED_HEAD_STATUSES = frozenset({403, 405, 501})

#: Bytes pulled from the HTTP stream at a time.
DOWNLOAD_CHUNK_BYTES = 1 << 16

#: The columns a bucket part carries: the ten of the table, plus the position
#: of the row in the source, the last tie-breaker of the deduplication.
PART_SCHEMA = {**BUCKET_SCHEMA, "bdnb_order": pl.Int64}


@dataclass(frozen=True)
class BdnbSource:
    """What a HEAD on the archive says: the identity of the file to read."""

    url: str
    etag: str | None
    last_modified: str | None
    content_length: int | None


@dataclass
class BdnbCounts:
    """What a pass read, kept and refused."""

    rows_read: int = 0
    rows_rejected: int = 0
    duplicates_dropped: int = 0
    rows_loaded: int = 0


# ---------------------------------------------------------------------------
# Source discovery — what to download, and whether it moved
# ---------------------------------------------------------------------------


def masked_url(url: str) -> str:
    """The URL without its credentials, query string or fragment.

    A source can be a pre-signed URL, or carry ``user:pass@``: neither the log
    nor the ``admin_task_run`` row that keeps the watermark may hold them.
    """
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return parts.path
    # the netloc minus its userinfo, kept as written: the port, and the
    # brackets of an IPv6 literal, are part of the identity of the host
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _raise_for_status(response: httpx.Response) -> None:
    """``raise_for_status``, with the source URL masked in the message.

    The message of an ``httpx.HTTPStatusError`` spells the whole URL, query
    string included; the error is recorded in ``admin_task_run.error``, which
    the administration screens expose.
    """
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        raise httpx.HTTPStatusError(
            str(error).replace(
                str(error.request.url), masked_url(str(error.request.url))
            ),
            request=error.request,
            response=error.response,
        ) from None


def discover_archive_url(client: httpx.Client, dataset_api_url: str) -> str:
    """The France CSV archive URL of the newest millésime the dataset lists."""
    response = client.get(dataset_api_url, timeout=REQUEST_TIMEOUT)
    _raise_for_status(response)
    dataset = masked_url(dataset_api_url)
    try:
        payload = response.json()
    except ValueError as error:
        raise ReferentielSyncSourceError(
            f"the dataset API of {dataset} did not answer a dataset"
        ) from error
    resources = payload.get("resources", []) if isinstance(payload, dict) else []
    archives = [
        (match["version"], url)
        for resource in resources
        if (
            match := FRANCE_ARCHIVE_RE.search(
                urlsplit(url := str(resource.get("url", ""))).path
            )
        )
    ]
    if not archives:
        raise ReferentielSyncSourceError(
            f"no {FRANCE_ARCHIVE_RE.pattern} resource in {dataset}"
        )
    # The millésime names sort chronologically ("2025-07-b" < "2026-02-b").
    return max(archives)[1]


def probe_bdnb_source(
    *,
    url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> BdnbSource:
    """Resolve the archive to read and HEAD it.

    The URL is, in order: the one given, the ``BDNB_SYNC_URL`` setting, or the
    newest France archive the dataset API lists. The identity of the file is
    the pair (resolved URL, ETag): the fetch follows redirects, but the
    comparison is made on the URL asked for, which stays stable across runs
    where the storage backend's own URLs do not.

    A server that refuses the ``HEAD`` — a mirror that only answers ``GET`` —
    still serves the archive: the identity is then empty, and the file is read
    without being compared to the previous run.
    """
    settings = get_rnb_referentiel_settings()
    with httpx.Client(
        transport=transport, follow_redirects=True, timeout=REQUEST_TIMEOUT
    ) as client:
        archive = (
            url
            or settings.bdnb_sync_url
            or discover_archive_url(client, settings.bdnb_sync_dataset_api_url)
        )
        response = client.head(archive, timeout=REQUEST_TIMEOUT)
        if response.status_code in REFUSED_HEAD_STATUSES:
            return BdnbSource(
                url=archive, etag=None, last_modified=None, content_length=None
            )
        _raise_for_status(response)
    length = response.headers.get("content-length")
    return BdnbSource(
        url=archive,
        etag=response.headers.get("etag"),
        last_modified=response.headers.get("last-modified"),
        content_length=int(length) if length and length.isdigit() else None,
    )


def same_source(previous: dict[str, Any] | None, source: BdnbSource) -> bool:
    """Whether a run already loaded this exact file.

    The comparison is made on the masked URL — what the run stores — and the
    ETag. Without an ETag there is nothing to compare: the archive is read
    again.
    """
    if previous is None or source.etag is None:
        return False
    stored = previous.get("source_url")
    if not isinstance(stored, str):
        return False
    return previous.get("etag") == source.etag and masked_url(stored) == masked_url(
        source.url
    )


def table_has_rows(database_url: str) -> bool:
    """Whether the target table exists and holds at least one row.

    The ETag watermark says what a run loaded, not what the table holds now: a
    ``downgrade``/``upgrade`` pair recreates it empty, and an operator can
    ``TRUNCATE`` or ``DROP`` it. An empty table is read again whatever the
    watermark says.

    It is read on the loader's own connection: an ORM session holding a lock
    on the table would block the swap that drops it.
    """
    with open_connection(database_url) as conn:
        exists = conn.execute(
            "SELECT to_regclass(%s) IS NOT NULL", (f"public.{TABLE_NAME}",)
        ).fetchone()[0]
        if not exists:
            return False
        return bool(
            conn.execute(
                sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(
                    sql.Identifier("public", TABLE_NAME)
                )
            ).fetchone()[0]
        )


# ---------------------------------------------------------------------------
# Streaming — the archive, and only the address member of it
# ---------------------------------------------------------------------------


def iter_adresse_csv(url: str, chunks: Iterable[bytes]) -> Iterator[bytes]:
    """The bytes of the ``adresse.csv`` member of whatever ``url`` streams.

    ``.tar.gz`` (the published archive, closed as soon as the member is read),
    ``.csv.gz`` and plain ``.csv`` are accepted: the two latter are what a test
    fixture or an operator's extranet copy looks like. The kind is read from the
    path of the URL: a signature or a download flag in its query string says
    nothing about the file.
    """
    path = urlsplit(url).path
    if path.endswith((".tar.gz", ".tgz")):
        yield from _iter_tar_member(
            gunzipped(chunks, require_eof=False), ADRESSE_MEMBER
        )
    elif path.endswith(".gz"):
        yield from gunzipped(chunks)
    else:
        yield from chunks


def _iter_tar_member(chunks: Iterator[bytes], member_name: str) -> Iterator[bytes]:
    """Yield one member of a tar stream, then stop reading it.

    The archive is read sequentially (``r|``) and abandoned as soon as the
    member is complete: in a real archive the members that follow weigh tens
    of GiB and are never pulled from the socket.
    """
    try:
        with tarfile.open(fileobj=_ChunkReader(chunks), mode="r|") as archive:
            for member in archive:
                if not member.isfile() or not _is_member(member.name, member_name):
                    continue
                handle = archive.extractfile(member)
                read = 0
                while block := handle.read(DOWNLOAD_CHUNK_BYTES):
                    read += len(block)
                    yield block
                if read != member.size:
                    raise _cut_short(
                        f"the archive ended after {read} of the {member.size}"
                        f" bytes of {member.name}"
                    )
                return
    except tarfile.ReadError as error:
        raise _tar_failure(error) from error
    raise ReferentielSyncSourceError(f"the archive holds no {member_name}")


#: ``tarfile`` messages that mean the stream stopped before the end of the
#: archive, rather than an archive that is not one.
TRUNCATED_TAR_MESSAGES = frozenset(
    {"unexpected end of data", "empty file", "truncated header"}
)

#: ``tarfile`` messages that mean the gzip layer refused the bytes.
CORRUPT_COMPRESSION_MESSAGES = frozenset({"invalid compressed data"})


def _tar_failure(error: tarfile.ReadError) -> Exception:
    """The error to raise for a ``tarfile`` failure.

    ``tarfile`` catches the gzip decoder's own errors and re-raises them as a
    ``ReadError``, and reads a stream that stops mid-member as "unexpected end
    of data". The first is a retryable corruption of the transfer, the second a
    download that was cut; anything else is an archive that is not the expected
    one.
    """
    message = str(error)
    if message in CORRUPT_COMPRESSION_MESSAGES or message.startswith("zlib error"):
        return zlib.error(message)
    if message in TRUNCATED_TAR_MESSAGES:
        return _cut_short(f"the archive ended before its end: {message}")
    return ReferentielSyncSourceError(f"the BDNB archive cannot be read: {message}")


def _cut_short(reason: str) -> httpx.RemoteProtocolError:
    """A download the server closed before the end of the file.

    An ``httpx.HTTPError`` like any other transport failure: the task retries
    it, where a source that cannot be used at all is not.
    """
    return httpx.RemoteProtocolError(reason)


def _is_member(name: str, member_name: str) -> bool:
    """Whether a tar member is the wanted file, at the root or in a directory."""
    return name == member_name or name.endswith(f"/{member_name}")


class _ChunkReader:
    """File-like reader over an iterator of byte chunks.

    ``tarfile`` in stream mode only asks for the bytes it parses, which is what
    keeps the archive's remaining members off the wire.
    """

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = iter(chunks)
        self._buffer = b""
        self._exhausted = False

    def read(self, size: int = -1) -> bytes:
        while not self._exhausted and (size < 0 or len(self._buffer) < size):
            try:
                self._buffer += next(self._chunks)
            except StopIteration:
                self._exhausted = True
        if size < 0:
            data, self._buffer = self._buffer, b""
            return data
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data


# ---------------------------------------------------------------------------
# Normalization — the canonical rows of the table
# ---------------------------------------------------------------------------


def normalize_bdnb_frame(frame: pl.DataFrame, *, order_start: int = 0) -> pl.DataFrame:
    """The canonical rows of a raw chunk of ``adresse.csv``.

    Empty cells become NULL, the BDNB column names become the table's, the
    Lambert-93 points are projected to WGS 84, and the rows the table could not
    hold are dropped: a key that is absent or longer than the 30 characters of
    ``cle_interop_ban``, a row without a commune code — it feeds
    ``code_insee``, a NOT NULL column, and is the fallback of ``code_postal``
    — or without a commune name.

    Duplicates are kept here — they only become visible across chunks, and the
    comparison that picks one is the deduplication's. ``bdnb_order`` carries the
    position of the row in the source, the last tie-breaker.
    """
    cleaned = empty_to_null(frame, READ_COLUMNS)
    valid = (
        pl.col("cle_interop_adr").is_not_null()
        & (pl.col("cle_interop_adr").str.len_chars() <= KEY_MAX_LENGTH)
        # The commune code feeds ``code_insee``, a NOT NULL column, and the
        # fallback of ``code_postal``: a row without one could not be written.
        & pl.col("code_commune_insee").is_not_null()
        & pl.col("libelle_commune").is_not_null()
    )
    mapped = cleaned.filter(valid).select(
        pl.col("cle_interop_adr").alias("cle_interop_ban"),
        parse_numero("numero").alias("numero"),
        pl.col("rep"),
        pl.when(pl.col("type_voie").is_not_null())
        .then(
            pl.concat_str(["type_voie", "nom_voie"], separator=" ", ignore_nulls=True)
        )
        .otherwise(pl.col("nom_voie"))
        .alias("nom_voie"),
        pl.coalesce(pl.col("code_postal"), pl.col("code_commune_insee")).alias(
            "code_postal"
        ),
        pl.col("code_commune_insee").alias("code_insee"),
        pl.col("libelle_commune").alias("nom_commune"),
        # The BDNB has no lieu-dit; the empty string is what referentiel_adresse
        # already holds for its rows, and the merge compares the two.
        pl.lit("").alias("nom_ld"),
        _wkt_coordinate("geom_adresse", 1).alias("easting"),
        _wkt_coordinate("geom_adresse", 2).alias("northing"),
    )
    lon, lat = _project_points(mapped["easting"], mapped["northing"])
    return mapped.with_columns(
        lon.alias("lon"),
        lat.alias("lat"),
        (pl.int_range(pl.len(), dtype=pl.Int64) + order_start).alias("bdnb_order"),
    ).select(list(PART_SCHEMA))


def _wkt_coordinate(col_name: str, ordinal: int) -> pl.Expr:
    """The ``ordinal``-th number of a Lambert-93 WKT point, as a float."""
    return (
        pl.col(col_name)
        .str.extract(WKT_POINT_RE, ordinal)
        .cast(pl.Float64, strict=False)
    )


@lru_cache(maxsize=1)
def _lambert93_to_wgs84() -> Transformer:
    """The Lambert-93 → WGS 84 transformer (built once per process)."""
    return Transformer.from_crs(CRS_LAMBERT_93, CRS_WGS_84, always_xy=True)


def _project_points(
    easting: pl.Series, northing: pl.Series
) -> tuple[pl.Series, pl.Series]:
    """Project the Lambert-93 points of a chunk to WGS 84, in one call.

    A pair that cannot be projected — no WKT, unparsable number, non-finite
    result, coordinates outside the WGS 84 bounds — becomes (NULL, NULL): a
    longitude kept without its latitude would invent a point in the ocean.
    """
    pairs = easting.is_not_null() & northing.is_not_null()
    positions = pairs.arg_true().to_list()
    lon: list[float | None] = [None] * len(easting)
    lat: list[float | None] = [None] * len(easting)
    if positions:
        longitudes, latitudes = _lambert93_to_wgs84().transform(
            easting.filter(pairs).to_list(), northing.filter(pairs).to_list()
        )
        for position, (longitude, latitude) in zip(
            positions, zip(longitudes, latitudes, strict=True), strict=True
        ):
            if _is_wgs84(longitude, latitude):
                lon[position] = float(longitude)
                lat[position] = float(latitude)
    return (
        pl.Series("lon", lon, dtype=pl.Float64),
        pl.Series("lat", lat, dtype=pl.Float64),
    )


def _is_wgs84(longitude: float, latitude: float) -> bool:
    """Whether a projected point is a usable WGS 84 coordinate."""
    return (
        math.isfinite(longitude)
        and math.isfinite(latitude)
        and -180.0 <= longitude <= 180.0
        and -90.0 <= latitude <= 90.0
    )


# ---------------------------------------------------------------------------
# Buckets — the source rows, cut by key
# ---------------------------------------------------------------------------


def write_buckets(
    url: str,
    workdir: Path,
    counts: BdnbCounts,
    *,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Stream the archive and write its normalized rows as bucket parts."""
    with httpx.Client(
        transport=transport, follow_redirects=True, timeout=REQUEST_TIMEOUT
    ) as client:
        with client.stream("GET", url, timeout=REQUEST_TIMEOUT) as response:
            _raise_for_status(response)
            _notify(on_progress, f"reading {masked_url(url)}")
            # ``iter_raw``: the stream *is* the archive, already compressed.
            # Decoding a Content-Encoding on the way would hand the gzip
            # decoder a stream it never compressed.
            _write_parts(
                iter_lines(
                    iter_adresse_csv(url, response.iter_raw(DOWNLOAD_CHUNK_BYTES))
                ),
                workdir,
                counts,
                on_progress=on_progress,
            )


def _write_parts(
    lines: Iterator[bytes],
    workdir: Path,
    counts: BdnbCounts,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Cut the lines of ``adresse.csv`` into normalized bucket parts."""
    header = next(lines, None)
    if header is None:
        raise ReferentielSyncSourceError("the BDNB address file is empty")
    separator = detect_separator(header)
    check_header(header_names(header, separator), READ_COLUMNS, SOURCE_LABEL)
    ordered = 0
    unparsable_total = 0
    for part, chunk in enumerate(iter_chunks(lines)):
        frame, unparsable = read_chunk(header, chunk, separator, READ_SCHEMA)
        counts.rows_read += len(chunk)
        counts.rows_rejected += unparsable
        unparsable_total += unparsable
        normalized = normalize_bdnb_frame(frame, order_start=ordered)
        counts.rows_rejected += frame.height - normalized.height
        ordered += normalized.height
        if normalized.height:
            write_bucket_parts(normalized, workdir, PART_PREFIX, part)
        _notify(on_progress, f"  {counts.rows_read:,} lines read")
    check_parsed_ratio(unparsable_total, counts.rows_read, SOURCE_LABEL)


def _bucket_path(workdir: Path, bucket: int) -> Path:
    return workdir / f"bdnb_{bucket:02d}.parquet"


# ---------------------------------------------------------------------------
# Deduplication — one row per interoperability key
# ---------------------------------------------------------------------------


def deduplicate_bdnb_frame(frame: pl.DataFrame) -> pl.DataFrame:
    """One row per ``cle_interop_ban``, chosen by a fixed order.

    The kept row is the one with a position first, then the easternmost and
    northernmost, then the smallest street number and the alphabetically first
    names; ``bdnb_order`` — the position in the source — breaks the remaining
    ties, so two runs on the same archive keep the same row.
    """
    if frame.is_empty():
        return frame.select(list(BUCKET_SCHEMA))
    has_position = pl.col("lon").is_not_null() & pl.col("lat").is_not_null()
    keys = [
        pl.col("has_position"),
        pl.col("lon"),
        pl.col("lat"),
        pl.col("numero"),
        pl.col("rep"),
        pl.col("nom_voie"),
        pl.col("code_postal"),
        pl.col("code_insee"),
        pl.col("nom_commune"),
        pl.col("bdnb_order"),
    ]
    return (
        frame.with_columns(has_position.alias("has_position"))
        .sort(
            by=keys,
            descending=[
                True,
                True,
                True,
                False,
                False,
                False,
                False,
                False,
                False,
                False,
            ],
            nulls_last=True,
        )
        .unique(subset=["cle_interop_ban"], keep="first", maintain_order=True)
        .select(list(BUCKET_SCHEMA))
    )


def deduplicate_buckets(
    workdir: Path,
    counts: BdnbCounts,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Deduplicate every bucket in place, freeing the parts as it goes."""
    for bucket in range(BUCKET_COUNT):
        parts = bucket_parts(workdir, PART_PREFIX, bucket)
        if not parts:
            continue
        frame = pl.scan_parquet([str(path) for path in parts]).collect()
        deduplicated = deduplicate_bdnb_frame(frame)
        counts.duplicates_dropped += frame.height - deduplicated.height
        counts.rows_loaded += deduplicated.height
        for path in parts:
            path.unlink()
        deduplicated.write_parquet(_bucket_path(workdir, bucket))
    _notify(
        on_progress,
        f"  {counts.rows_loaded:,} distinct addresses"
        f" ({counts.duplicates_dropped:,} duplicates dropped)",
    )


# ---------------------------------------------------------------------------
# Load — shadow table, then one short swap
# ---------------------------------------------------------------------------


def load_into_database(
    database_url: str,
    workdir: Path,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Copy the deduplicated buckets into ``public.referentiel_adresse_bdnb``.

    The table is rebuilt in a shadow schema — copy, primary key, comments — and
    swapped into ``public`` in one short transaction: readers block for
    milliseconds, and a failure before the swap leaves the current dataset
    untouched. Each bucket file is deleted once copied. A failure after the
    copy drops the work schema before it propagates: it holds gigabytes that
    no run would read again.
    """
    with open_connection(database_url) as conn:
        try:
            referentiel_load.create_shadow_table(
                conn,
                schema=WORK_SCHEMA,
                shadow_table=SHADOW_TABLE,
                like_table=TABLE_NAME,
            )
            _notify(on_progress, f"  copying into {WORK_SCHEMA}.{SHADOW_TABLE}")
            for bucket in range(BUCKET_COUNT):
                path = _bucket_path(workdir, bucket)
                if not path.exists():
                    continue
                referentiel_load.copy_rows(
                    conn,
                    schema=WORK_SCHEMA,
                    table=SHADOW_TABLE,
                    columns=TABLE_COLUMNS,
                    rows=pl.read_parquet(path).select(TABLE_COLUMNS).iter_rows(),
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
            referentiel_load.apply_comments(
                conn,
                schema=WORK_SCHEMA,
                shadow_table=SHADOW_TABLE,
                model_table=ReferentielAdresseBdnb.__table__,
            )
            _notify(on_progress, f"  swapping into public.{TABLE_NAME}")
            referentiel_load.swap_shadow_table(
                conn, schema=WORK_SCHEMA, shadow_table=SHADOW_TABLE, table=TABLE_NAME
            )
            _notify(on_progress, f"  analyzing public.{TABLE_NAME}")
            referentiel_load.analyze_table(conn, table=TABLE_NAME)
        except BaseException:
            _drop_work_schema_quietly(conn)
            raise


def _drop_work_schema_quietly(conn: Connection) -> None:
    """Drop the work schema of a failed load, without masking its error."""
    try:
        referentiel_load.drop_work_schema(conn, schema=WORK_SCHEMA)
    except Exception:
        logger.warning(
            "the work schema %s of the failed load could not be dropped",
            WORK_SCHEMA,
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# The pass, and the task that runs it
# ---------------------------------------------------------------------------


def load_bdnb_adresse(
    *,
    url: str,
    database_url: str,
    min_rows: int,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> BdnbCounts:
    """Download, normalize, deduplicate the BDNB addresses and replace the table.

    The circuit breaker closes before anything is written: a source under
    ``min_rows`` distinct addresses leaves the current table in place. A floor
    under 1 is refused: it would let an empty address file replace the table.
    """
    if min_rows < 1:
        raise ValueError(f"the floor of rows must be at least 1, got {min_rows}")
    counts = BdnbCounts()
    with tempfile.TemporaryDirectory(prefix="ipper_bdnb_sync_") as directory:
        workdir = Path(directory)
        write_buckets(
            url, workdir, counts, transport=transport, on_progress=on_progress
        )
        _notify(
            on_progress,
            f"  {counts.rows_read:,} lines read"
            f" ({counts.rows_rejected:,} rejected), deduplicating",
        )
        deduplicate_buckets(workdir, counts, on_progress=on_progress)
        if counts.rows_loaded < min_rows:
            raise ReferentielSyncCircuitBreakerError(
                f"the BDNB source holds {counts.rows_loaded:,} distinct addresses,"
                f" under the {min_rows:,} floor: refusing to replace"
                f" public.{TABLE_NAME}"
            )
        load_into_database(database_url, workdir, on_progress=on_progress)
    return counts


async def sync_bdnb_adresse(
    session: AsyncSession,
    *,
    force: bool = False,
    url: str | None = None,
    min_rows: int | None = None,
    database_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Reload ``referentiel_adresse_bdnb`` from the BDNB, unless it is unchanged.

    The identity of the last loaded archive is the (URL, ETag) pair a
    succeeded run left in its ``admin_task_run`` row: the same pair is not read
    again, and a millésime the publisher republished (new ETag) is. The pair is
    not enough on its own: the table must still hold rows, or a table emptied
    by a ``TRUNCATE``, a ``DROP`` or a downgrade would keep answering that the
    archive is unchanged, and stay empty.

    Returns the counters of the pass and the identity of the source, which the
    caller stores as the result of the task run — the next run's watermark.

    The session is committed as soon as the watermark is read: the state of the
    table is checked and the archive is probed and loaded on connections of
    their own, so the pooled connection of the session goes back to the pool
    while the archive downloads — and no lock it held can block the swap.
    """
    settings = get_rnb_referentiel_settings()
    target = database_url or get_postgres_settings().database_url
    previous = await latest_succeeded_result(session, TASK_NAME, with_identity=True)
    await session.commit()
    loaded = not force and await asyncio.to_thread(table_has_rows, target)
    source = await asyncio.to_thread(probe_bdnb_source, url=url, transport=transport)
    identity = {
        "source_url": masked_url(source.url),
        "etag": source.etag,
        "last_modified": source.last_modified,
        "content_length": source.content_length,
        "skipped_unchanged_etag": False,
    }
    if loaded and same_source(previous, source):
        return {**identity, "skipped_unchanged_etag": True}
    counts = await asyncio.to_thread(
        load_bdnb_adresse,
        url=source.url,
        database_url=target,
        min_rows=settings.bdnb_sync_min_rows if min_rows is None else min_rows,
        transport=transport,
        on_progress=on_progress,
    )
    return {**identity, **asdict(counts)}


async def bdnb_source_is_loaded(session: AsyncSession) -> bool:
    """Whether ``referentiel_adresse_bdnb`` holds at least one address.

    The BAN sync reads the table as the BDNB side of the merge: an empty one
    means the millésime has never been loaded, and the sync may load it first.
    """
    stmt = select(ReferentielAdresseBdnb.cle_interop_ban).limit(1)
    return (await session.execute(stmt)).first() is not None


def _notify(on_progress: Callable[[str], None] | None, message: str) -> None:
    if on_progress is not None:
        on_progress(message)
