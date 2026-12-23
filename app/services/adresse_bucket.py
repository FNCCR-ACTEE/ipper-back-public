"""Bucket partitioning and normalization expressions shared by the address streams.

The BDNB source table, the BAN file and the current ``referentiel_adresse`` are
cut into the same buckets so that a row of one stream meets the rows of the
others in one memory-bounded pass: a key always lands in the same bucket,
whatever the frame it comes from.

The routing uses Polars' hash with an explicit seed: it is stable from one
process to the next, unlike ``hash()`` (seeded per process by
``PYTHONHASHSEED``), which would send the same key to different buckets in two
runs and make the merge silently drop rows.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl


#: Buckets of a stream: one bucket of the national address dataset (~28 M
#: rows) holds ~440k rows, which fits in memory with room to spare.
BUCKET_COUNT = 64

#: The canonical columns of the address streams, in the order the merge
#: compares them.
BUCKET_SCHEMA = {
    "cle_interop_ban": pl.String,
    "numero": pl.Int32,
    "rep": pl.String,
    "nom_voie": pl.String,
    "code_postal": pl.String,
    "code_insee": pl.String,
    "nom_commune": pl.String,
    "nom_ld": pl.String,
    "lon": pl.Float64,
    "lat": pl.Float64,
}


def bucket_expr(col_name: str = "cle_interop_ban") -> pl.Expr:
    """The bucket of a row, as a ``UInt8`` in ``0 .. BUCKET_COUNT - 1``.

    The seed is explicit: Polars' hash is stable for one version and one seed
    from process to process, which is all the streams need — they are read by
    the same image.
    """
    return (pl.col(col_name).hash(seed=0) % BUCKET_COUNT).cast(pl.UInt8)


def parse_numero(col_name: str = "numero") -> pl.Expr:
    """The street number as an integer, read like the Spark cast of ``ipper-data``.

    ``"12"`` and ``"12.5"`` give 12, ``"12bis"`` and an empty cell give NULL.
    """
    return (
        pl.col(col_name)
        .cast(pl.String)
        .str.strip_chars()
        .str.extract(r"^\+?(-?\d+)(?:\.\d*)?$", 1)
        .cast(pl.Int32, strict=False)
    )


def write_bucket_parts(
    frame: pl.DataFrame, workdir: Path, prefix: str, part: int
) -> None:
    """Write the rows of a chunk to the part file of their bucket.

    A stream is read in chunks, so one bucket is spread over the part files of
    every chunk it received: ``{prefix}_{bucket:02d}.{part:05d}.parquet`` names
    the parts in the order they were written.
    """
    partitioned = frame.with_columns(bucket_expr().alias("__bucket"))
    groups = partitioned.partition_by("__bucket", as_dict=True, include_key=False)
    for key, group in groups.items():
        bucket = int(key[0]) if isinstance(key, tuple) else int(key)
        group.write_parquet(workdir / f"{prefix}_{bucket:02d}.{part:05d}.parquet")


def bucket_parts(workdir: Path, prefix: str, bucket: int) -> list[Path]:
    """The part files of one bucket, in the order they were written."""
    return sorted(workdir.glob(f"{prefix}_{bucket:02d}.*.parquet"))


def read_bucket(
    workdir: Path,
    prefix: str,
    bucket: int,
    schema: Mapping[str, Any],
) -> pl.DataFrame:
    """The rows of one bucket, or an empty frame carrying the canonical schema.

    An empty frame rather than ``None``: every bucket goes through the same
    merge and diff, and a bucket with no row of one stream is an ordinary case
    (the two datasets do not cover the same keys).
    """
    parts = bucket_parts(workdir, prefix, bucket)
    if not parts:
        return pl.DataFrame(schema=dict(schema))
    return pl.scan_parquet([str(path) for path in parts]).collect()


def empty_to_null(frame: pl.DataFrame, columns: Sequence[str]) -> pl.DataFrame:
    """Replace the empty strings of ``columns`` with NULL.

    The CSV files of the reference datasets write "no value" as an empty cell,
    while the tables and the merge compare NULL. Columns the frame does not
    carry are ignored.
    """
    present = [column for column in columns if column in frame.columns]
    return frame.with_columns(
        [
            pl.when(pl.col(column) == "")
            .then(None)
            .otherwise(pl.col(column))
            .alias(column)
            for column in present
        ]
    )
