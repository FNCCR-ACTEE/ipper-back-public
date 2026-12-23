"""Chunked reading of the reference datasets' CSV files.

The BDNB ``adresse.csv`` member — 3.7 GiB once decompressed — and the BAN
``adresses-france.csv.gz`` weigh hundreds of megabytes on the wire:
:func:`iter_lines` splits the decompressed byte stream
into lines without holding more than one of them, :func:`iter_chunks` groups the
lines into chunks of a bounded size, and :func:`read_chunk` parses one chunk
with Polars — falling back to the standard library's reader line by line when
the upstream file carries an unescaped quote, which makes the CSV parser refuse
the whole chunk.

The lines that cannot be read even then are counted rather than silently lost,
and :func:`check_parsed_ratio` refuses a source where too many of them failed:
that is what tells a corrupt file from a handful of malformed rows. Rows the
*validity* filter of a loader refuses are data, not corruption — they are
counted by the caller and never stop a load.

Nothing here knows the columns of a file: the caller passes the schema it reads
and the columns it cannot do without.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
import csv
import io
import logging
from typing import Any
import zlib

import httpx
import polars as pl

from app.exceptions.referentiel import ReferentielSyncSourceError


logger = logging.getLogger(__name__)

GZIP_WBITS = 16 + zlib.MAX_WBITS

#: Lines normalized in one Polars frame, and the byte cap that ends a chunk
#: first when the lines are unusually long.
CHUNK_ROWS = 250_000
CHUNK_BYTES = 32 * 1024 * 1024

#: Share of the lines of a file that may fail to *parse* before the whole
#: source is declared corrupt, instead of being dropped row by row.
MAX_REJECTED_RATIO = 0.001

#: Longest line :func:`iter_lines` buffers. A line is only yielded once its
#: newline is read, so a stream that never sends one — a file that is not the
#: CSV it is taken for — would grow the pending buffer without bound.
MAX_LINE_BYTES = 4 * 1024 * 1024


def iter_lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Split a byte stream into lines, keeping no more than one in memory.

    A line longer than ``MAX_LINE_BYTES`` is refused rather than yielded or
    buffered: the files this reads have lines of a few hundred bytes, and a
    stream that never ends one would hold the whole file in memory.
    """
    pending = b""
    for chunk in chunks:
        pending += chunk
        *lines, pending = pending.split(b"\n")
        for line in lines:
            _check_line_length(line)
            yield line[:-1] if line.endswith(b"\r") else line
        _check_line_length(pending)
    if pending:
        yield pending[:-1] if pending.endswith(b"\r") else pending


def _check_line_length(line: bytes) -> None:
    """Refuse a line the reader would hold whole in memory.

    Called on every line read and on the unterminated remainder of a chunk: a
    decompressor hands its output over in blocks of its own size, so a long
    line can arrive complete as well as in pieces.
    """
    if len(line) > MAX_LINE_BYTES:
        raise ReferentielSyncSourceError(
            f"a line is longer than {MAX_LINE_BYTES:,} bytes:"
            " the stream is not the expected CSV"
        )


def iter_chunks(lines: Iterator[bytes]) -> Iterator[list[bytes]]:
    """Group the lines of the file into chunks of at most ``CHUNK_ROWS``."""
    chunk: list[bytes] = []
    size = 0
    for line in lines:
        chunk.append(line)
        size += len(line)
        if len(chunk) >= CHUNK_ROWS or size >= CHUNK_BYTES:
            yield chunk
            chunk, size = [], 0
    if chunk:
        yield chunk


def gunzipped(chunks: Iterable[bytes], *, require_eof: bool = True) -> Iterator[bytes]:
    """Decompress a gzip stream chunk by chunk.

    A file may be compressed as several chained members (``bgzip``, ``pigz``):
    the decoder stops at the end of a member and hands the rest back as unused
    data, so the members that follow are decompressed as they come — stopping
    at the first one would silently lose every line past it.

    ``require_eof`` is what tells a complete download from one the server cut
    mid-file: the trailer (CRC and length) of a member is only verified when
    the decoder reaches it, and a stream that ends between two of them ends
    without an error. A stream read for its first part only — the address
    member of an archive that weighs tens of GiB — does not ask.
    """
    decoder = zlib.decompressobj(GZIP_WBITS)
    # a stream with no byte at all never reaches a trailer either
    incomplete = True
    for chunk in chunks:
        while chunk:
            data = decoder.decompress(chunk)
            if data:
                yield data
            if not decoder.eof:
                incomplete = True
                break
            # the member is complete: what follows it is the next member
            chunk = decoder.unused_data
            decoder = zlib.decompressobj(GZIP_WBITS)
            incomplete = False
    tail = decoder.flush()
    if tail:
        yield tail
    if require_eof and incomplete:
        raise httpx.RemoteProtocolError("the gzip stream ended before its trailer")


def detect_separator(header: bytes) -> str:
    """The separator of the file, read from its header line."""
    text = header.decode("utf-8", errors="replace")
    return ";" if text.count(";") >= text.count(",") else ","


def header_names(header: bytes, separator: str) -> list[str]:
    """The column names of the file, as its header line spells them."""
    return [
        name.strip().strip('"')
        for name in header.decode("utf-8", errors="replace").split(separator)
    ]


def check_header(names: Sequence[str], columns: Sequence[str], source: str) -> None:
    """Refuse a file whose header misses a column the loader reads."""
    missing = [column for column in columns if column not in names]
    if missing:
        raise ReferentielSyncSourceError(f"{source} has no {', '.join(missing)} column")


def read_chunk(
    header: bytes,
    lines: Sequence[bytes],
    separator: str,
    schema: Mapping[str, Any],
) -> tuple[pl.DataFrame, int]:
    """Parse one chunk of lines, and count the lines that would not parse.

    ``schema`` maps every column the loader reads to its Polars type: the
    reader takes the names and the types from it, so a column of the file the
    loader does not read is ignored, and an empty cell stays text.

    The upstream files occasionally carry an unescaped quote, which makes the
    CSV parser refuse the whole chunk: the chunk is then read again line by line
    with the standard library's lenient reader, and the lines that cannot be
    read even then are counted rather than silently lost.
    """
    payload = b"\n".join([header, *lines]) + b"\n"
    try:
        frame = pl.read_csv(
            io.BytesIO(payload),
            separator=separator,
            quote_char='"',
            truncate_ragged_lines=True,
            schema=dict(schema),
            extra_columns="ignore",
        )
        return frame, 0
    except pl.exceptions.PolarsError as error:
        logger.warning(
            "A chunk of %d lines did not parse as a whole (%s), reading it line"
            " by line",
            len(lines),
            error,
        )
        return _read_line_by_line(
            header_names(header, separator), lines, separator, schema
        )


def _read_line_by_line(
    names: Sequence[str],
    lines: Sequence[bytes],
    separator: str,
    schema: Mapping[str, Any],
) -> tuple[pl.DataFrame, int]:
    """Read a chunk one line at a time, counting the lines that cannot be read.

    A line is short when it stops before the last column the loader reads — the
    columns past that one, which the loader ignores, may be missing without
    making the row unreadable.
    """
    rows: list[dict[str, str]] = []
    rejected = 0
    last_read = max((names.index(name) for name in schema if name in names), default=-1)
    for line in lines:
        cells = _split_line(line, separator)
        if cells is None or len(cells) <= last_read:
            rejected += 1
            continue
        rows.append(dict(zip(names, cells, strict=False)))
    return _frame_of(rows, schema), rejected


def _split_line(line: bytes, separator: str) -> list[str] | None:
    """The cells of one line, or ``None`` when it cannot be decoded or read."""
    try:
        text = line.decode("utf-8")
    except UnicodeDecodeError:
        return None
    try:
        return next(csv.reader([text], delimiter=separator, quotechar='"'))
    except csv.Error:
        return None


def _frame_of(
    rows: Sequence[Mapping[str, str]], schema: Mapping[str, Any]
) -> pl.DataFrame:
    """The columns the loader reads, out of the parsed rows."""
    return pl.DataFrame(
        {name: [row.get(name) for row in rows] for name in schema},
        schema=dict(schema),
    )


def check_parsed_ratio(unparsable: int, read: int, source: str) -> None:
    """Refuse a source whose unreadable lines exceed the tolerated share."""
    if unparsable / max(read, 1) > MAX_REJECTED_RATIO:
        raise ReferentielSyncSourceError(
            f"{unparsable:,} of the {read:,} lines of {source} could not be"
            " parsed: the file is corrupt or not an address file"
        )
