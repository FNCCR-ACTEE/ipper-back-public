"""Read the BAN address file and merge it with the BDNB addresses.

The BAN (Base Adresse Nationale) publishes ``adresses-france.csv.gz``, one row
per address keyed by its interoperability key. ``referentiel_adresse`` holds the
merge of that file with the BDNB ``adresse`` table
(``referentiel_adresse_bdnb``): the BAN wins where it has a value, the BDNB
fills what it lacks.

This module holds the Polars passes of that merge — no database, no network:

1. :func:`partition_ban_gzip_stream` gunzips the file, normalizes its rows and
   cuts them into the 64 hash buckets of :mod:`app.services.adresse_bucket`:
   a key lands in the same bucket whatever stream it comes from;
2. :func:`dedup_and_merge_bucket` settles the repeated BAN keys (deterministic
   order, so an unchanged file settles the same way) and joins the bucket in
   full with the BDNB rows of the same keys;
3. :func:`diff_merged_bucket` compares the merged rows with the ones
   ``referentiel_adresse`` currently holds and returns what to insert, update
   and delete.

Coordinates travel as two floats through the whole pass — no WKB to parse on
28 M rows — and only the rows the diff keeps are encoded as EWKB, by
:func:`point_ewkb_hex`.
"""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
import struct

import polars as pl

from app.constants.geo import SRID_WGS_84
from app.exceptions.referentiel import ReferentielSyncSourceError
from app.models.referentiel.adresse import ReferentielAdresse
from app.services.adresse_bucket import (
    BUCKET_SCHEMA,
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


#: Prefix of the bucket parts a pass writes into its work directory, and the
#: name the messages give the file.
PART_PREFIX = "ban_raw"
SOURCE_LABEL = "the BAN address file"

#: The columns the loader reads, as the upstream file spells them. Every one of
#: them is read as text: ``numero`` is parsed afterwards and ``lon``/``lat`` are
#: cast afterwards, which is what keeps the empty cells apart from the zeroes.
READ_COLUMNS = (
    "id",
    "numero",
    "rep",
    "nom_voie",
    "nom_ld",
    "code_postal",
    "code_insee",
    "nom_commune",
    "lon",
    "lat",
)

READ_SCHEMA = {name: pl.String for name in READ_COLUMNS}

#: Length of ``cle_interop_ban``: a longer key could not be written to the
#: table, nor meet its BDNB counterpart.
KEY_MAX_LENGTH = ReferentielAdresse.__table__.columns["cle_interop_ban"].type.length

#: The columns of the merged row that come from one source or the other.
MERGED_COLUMNS = (
    "numero",
    "rep",
    "nom_voie",
    "code_postal",
    "code_insee",
    "nom_commune",
    "nom_ld",
)

#: The order repeated BAN keys are settled by: smallest number, then the
#: alphabetically first names, then the westernmost and southernmost point.
DEDUP_COLUMNS = (
    "numero",
    "rep",
    "nom_voie",
    "nom_ld",
    "code_postal",
    "code_insee",
    "nom_commune",
    "lon",
    "lat",
)

#: Metres per degree of latitude and of longitude at the equator: the
#: equirectangular approximation the position tolerance is measured with, a
#: metre of accuracy at the scale of an address.
METRES_PER_DEGREE_LAT = 111_139.0
METRES_PER_DEGREE_LON = 111_320.0

#: EWKB type word of a 2D point carrying its SRID (``0x20000000 | 1``).
EWKB_POINT_TYPE = 0x20000001


@dataclass
class BanCounts:
    """What a pass of the BAN file read, kept and refused."""

    rows_read: int = 0
    rows_valid: int = 0
    rows_rejected: int = 0


@dataclass(frozen=True)
class BucketDiff:
    """What one bucket changes in ``referentiel_adresse``.

    ``upserts`` carries the target rows (inserted and updated alike), ``deletes``
    the keys that left the merged dataset.
    """

    upserts: pl.DataFrame
    deletes: pl.DataFrame
    inserted: int
    updated: int
    unchanged: int
    deleted: int


# ---------------------------------------------------------------------------
# Reading — the gzip stream cut into normalized bucket parts
# ---------------------------------------------------------------------------


def iter_ban_lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """The lines of the BAN file, gunzipped as the stream arrives."""
    return iter_lines(gunzipped(chunks))


def partition_ban_gzip_stream(
    chunks: Iterable[bytes],
    workdir: Path,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> BanCounts:
    """Gunzip the BAN file, normalize its rows and write them as bucket parts.

    The stream is read once and never held whole: a chunk of lines is parsed,
    normalized and appended to the parts of its buckets before the next one is
    read. Two files that cannot be used at all — no column the merge reads,
    more unreadable lines than :data:`MAX_REJECTED_RATIO` tolerates — raise
    before any row is kept.
    """
    counts = BanCounts()
    lines = iter_ban_lines(chunks)
    header = next(lines, None)
    if header is None:
        raise ReferentielSyncSourceError("the BAN address file is empty")
    separator = detect_separator(header)
    check_header(header_names(header, separator), READ_COLUMNS, SOURCE_LABEL)
    unparsable_total = 0
    for part, chunk in enumerate(iter_chunks(lines)):
        frame, unparsable = read_chunk(header, chunk, separator, READ_SCHEMA)
        counts.rows_read += len(chunk)
        counts.rows_rejected += unparsable
        unparsable_total += unparsable
        normalized = normalize_ban_frame(frame)
        counts.rows_valid += normalized.height
        counts.rows_rejected += frame.height - normalized.height
        if normalized.height:
            write_bucket_parts(normalized, workdir, PART_PREFIX, part)
        _notify(on_progress, f"  {counts.rows_read:,} lines read")
    check_parsed_ratio(unparsable_total, counts.rows_read, SOURCE_LABEL)
    return counts


def normalize_ban_frame(frame: pl.DataFrame) -> pl.DataFrame:
    """The canonical rows of a raw chunk of the BAN file.

    Empty cells become NULL, the BAN column names become the table's, and the
    rows the table could not hold are dropped: a key that is absent, empty or
    longer than ``cle_interop_ban``, or a row without the commune code and name
    ``referentiel_adresse`` declares NOT NULL.

    The postal code of an overseas commune is absent from the BAN file, and it
    stays NULL here: the merge fills it — with the BDNB's own postal code when
    that source has one, and with the INSEE code only as a last resort.

    A coordinate pair that cannot be used — one of the two missing, a ``NaN``,
    an infinite value, a value outside the WGS 84 bounds — becomes (NULL, NULL)
    as a whole: a longitude kept without its latitude would invent a point in
    the ocean.
    """
    cleaned = empty_to_null(frame, READ_COLUMNS)
    valid = (
        pl.col("id").is_not_null()
        & (pl.col("id").str.len_chars() >= 1)
        & (pl.col("id").str.len_chars() <= KEY_MAX_LENGTH)
        & pl.col("code_insee").is_not_null()
        & pl.col("nom_commune").is_not_null()
    )
    mapped = cleaned.filter(valid).select(
        pl.col("id").alias("cle_interop_ban"),
        parse_numero("numero").alias("numero"),
        pl.col("rep"),
        pl.col("nom_voie"),
        pl.col("nom_ld"),
        pl.col("code_postal"),
        pl.col("code_insee"),
        pl.col("nom_commune"),
        pl.col("lon").cast(pl.Float64, strict=False).alias("lon"),
        pl.col("lat").cast(pl.Float64, strict=False).alias("lat"),
    )
    lon, lat = _wgs84_pair(mapped["lon"], mapped["lat"])
    return mapped.with_columns(lon, lat).select(list(BUCKET_SCHEMA))


def _wgs84_pair(lon: pl.Series, lat: pl.Series) -> tuple[pl.Expr, pl.Expr]:
    """The coordinates, both set to NULL when the pair is not usable."""
    usable = (
        lon.is_finite()
        & lat.is_finite()
        & lon.is_between(-180.0, 180.0)
        & lat.is_between(-90.0, 90.0)
    ).fill_null(False)
    return (
        pl.when(usable).then(lon).otherwise(None),
        pl.when(usable).then(lat).otherwise(None),
    )


# ---------------------------------------------------------------------------
# Merge — one row per key, the BAN winning over the BDNB
# ---------------------------------------------------------------------------


def deduplicate_ban_frame(frame: pl.DataFrame) -> pl.DataFrame:
    """One row per ``cle_interop_ban``, chosen by a fixed order.

    The BAN repeats a few keys (about one in a thousand), mostly with another
    number or position. The order is total — smallest street number, a numbered
    row before a row without one, alphabetically first names, westernmost and
    southernmost point — so an unchanged file always settles the same way and
    the diff sees no move. Two rows identical on every one of those columns are
    the same row.
    """
    if frame.is_empty():
        return frame.select(list(BUCKET_SCHEMA))
    return (
        frame.sort(by=list(DEDUP_COLUMNS), nulls_last=True)
        .unique(subset=["cle_interop_ban"], keep="first", maintain_order=True)
        .select(list(BUCKET_SCHEMA))
    )


def dedup_and_merge_bucket(
    ban_frames: Sequence[pl.DataFrame], bdnb_frame: pl.DataFrame
) -> tuple[pl.DataFrame, int]:
    """The merged rows of one bucket, and the repeated BAN keys dropped.

    ``ban_frames`` are the parts of one bucket, in the order the chunks were
    read; the deduplication is what makes that order irrelevant.
    """
    ban = (
        pl.concat(ban_frames)
        if ban_frames
        else pl.DataFrame(schema=dict(BUCKET_SCHEMA))
    )
    deduplicated = deduplicate_ban_frame(ban)
    return (
        merge_ban_bdnb(deduplicated, bdnb_frame),
        ban.height - deduplicated.height,
    )


def merge_ban_bdnb(ban: pl.DataFrame, bdnb: pl.DataFrame) -> pl.DataFrame:
    """The BAN rows joined in full with the BDNB ones, one row per key.

    Every scalar is ``coalesce(ban, bdnb)``: the BAN wins where it has a value,
    the BDNB fills what it lacks. The coordinates are coalesced as a pair — a
    row never takes the longitude of one source and the latitude of the other.

    The postal code is the one scalar whose fallback goes further: a commune
    the BAN gives no postal code to keeps the BDNB's, and only falls back on
    the INSEE code — the value the NOT NULL column of either source carries in
    its place — when neither source has a postal code.
    """
    joined = ban.join(
        bdnb, on="cle_interop_ban", how="full", coalesce=True, suffix="_bdnb"
    )
    ban_has_position = pl.col("lon").is_not_null() & pl.col("lat").is_not_null()
    return joined.select(
        pl.col("cle_interop_ban"),
        pl.coalesce("numero", "numero_bdnb").alias("numero"),
        pl.coalesce("rep", "rep_bdnb").alias("rep"),
        pl.coalesce("nom_voie", "nom_voie_bdnb").alias("nom_voie"),
        pl.coalesce(
            "code_postal", "code_postal_bdnb", "code_insee", "code_insee_bdnb"
        ).alias("code_postal"),
        pl.coalesce("code_insee", "code_insee_bdnb").alias("code_insee"),
        pl.coalesce("nom_commune", "nom_commune_bdnb").alias("nom_commune"),
        pl.coalesce("nom_ld", "nom_ld_bdnb").alias("nom_ld"),
        pl.when(ban_has_position)
        .then(pl.col("lon"))
        .otherwise(pl.col("lon_bdnb"))
        .alias("lon"),
        pl.when(ban_has_position)
        .then(pl.col("lat"))
        .otherwise(pl.col("lat_bdnb"))
        .alias("lat"),
    )


# ---------------------------------------------------------------------------
# Diff — what the merged rows change in the current table
# ---------------------------------------------------------------------------


def diff_merged_bucket(
    merged: pl.DataFrame, current: pl.DataFrame, tolerance_m: float
) -> BucketDiff:
    """What the merged rows of one bucket change in the current table.

    A key the current table does not hold is inserted, a key the merged rows no
    longer hold is deleted, and a key held by both is updated only when a value
    changed, when its position presence changed, or when it moved further than
    ``tolerance_m`` metres — a position a metre close is the same address, and
    rewriting it would churn a fifth of the table for nothing.
    """
    joined = merged.with_columns(pl.lit(True).alias("__in_target")).join(
        current.with_columns(pl.lit(True).alias("__in_current")),
        on="cle_interop_ban",
        how="full",
        coalesce=True,
        suffix="_cur",
    )
    in_target = pl.col("__in_target").is_not_null()
    in_current = pl.col("__in_current").is_not_null()
    inserted = joined.filter(~in_current).select(list(BUCKET_SCHEMA))
    updated = joined.filter(in_target & in_current & _changed_expr(tolerance_m)).select(
        list(BUCKET_SCHEMA)
    )
    deletes = joined.filter(~in_target).select("cle_interop_ban")
    return BucketDiff(
        upserts=pl.concat([inserted, updated]),
        deletes=deletes,
        inserted=inserted.height,
        updated=updated.height,
        # every joined row is exactly one of the four: an insertion, an update,
        # a deletion, or an address the table already holds
        unchanged=joined.height - inserted.height - updated.height - deletes.height,
        deleted=deletes.height,
    )


def _changed_expr(tolerance_m: float) -> pl.Expr:
    """The joined rows whose values or position differ from the current ones."""
    scalar_changed = pl.any_horizontal(
        pl.col(name).ne_missing(pl.col(f"{name}_cur")) for name in MERGED_COLUMNS
    )
    target_has_position = pl.col("lon").is_not_null() & pl.col("lat").is_not_null()
    current_has_position = (
        pl.col("lon_cur").is_not_null() & pl.col("lat_cur").is_not_null()
    )
    dy_m = (pl.col("lat") - pl.col("lat_cur")) * METRES_PER_DEGREE_LAT
    dx_m = (
        (pl.col("lon") - pl.col("lon_cur"))
        * METRES_PER_DEGREE_LON
        * ((pl.col("lat") + pl.col("lat_cur")) * 0.5).radians().cos()
    )
    moved = (
        pl.when(target_has_position & current_has_position)
        .then(dx_m * dx_m + dy_m * dy_m > tolerance_m * tolerance_m)
        .otherwise(False)
    )
    return scalar_changed | (target_has_position != current_has_position) | moved


def point_ewkb_hex(lon: float, lat: float) -> str:
    """The hex EWKB of a WGS 84 point: the encoding the write port stores.

    A little-endian point with its SRID embedded in the type word — the same
    encoding the data team's payloads carry, so the database reads it with
    ``ST_GeomFromEWKB(decode(…, 'hex'))`` and keeps both doubles exact.
    """
    return struct.pack("<BII2d", 1, EWKB_POINT_TYPE, SRID_WGS_84, lon, lat).hex()


def _notify(on_progress: Callable[[str], None] | None, message: str) -> None:
    if on_progress is not None:
        on_progress(message)
