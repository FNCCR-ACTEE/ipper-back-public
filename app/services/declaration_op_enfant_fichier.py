"""Check of an uploaded SIREN file for the child-OP perimeter (IS-1922).

Reads column A of a ``.csv`` / ``.xlsx`` file, normalizes every value and
classifies it as retained (a known collectivité), or ignored with a reason.
Nothing is persisted here: the retained SIRENs are later submitted through
``POST /declarations-op-enfants`` (IS-1923).

The parsing / classification helpers are pure functions (no DB access) so they
can be unit-tested without a session; only :func:`validate_siren_file` touches
the database, read-only.

The upload is capped at 1 Mo by the route, and an ``.xlsx`` (a zip) is also
refused when its declared decompressed size exceeds a budget, so a tiny
"zip bomb" cannot make openpyxl stream hundreds of MB of sheet XML.
"""

import csv
from dataclasses import dataclass, field
import io
import logging
import math
import re
import zipfile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    DECLARATION_OP_ENFANT_FICHIER_EXTENSIONS,
    DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS,
    DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES,
)
from app.enums.declaration_op_enfant_motif import DeclarationOpEnfantMotifEnum
from app.exceptions.declaration_op_enfant import (
    DeclarationOpEnfantFichierDecompresseTropVolumineuxError,
    DeclarationOpEnfantFichierFormatNonSupporteError,
    DeclarationOpEnfantFichierIllisibleError,
    DeclarationOpEnfantFichierTropVolumineuxError,
)
from app.schemas.declaration_op_enfant import (
    DeclarationOpEnfantControleFichierResponse,
    DeclarationOpEnfantLigneIgnoreeResponse,
    DeclarationOpEnfantLigneRetenueResponse,
)
from app.services.organisme_public import get_ancestor_ids, get_op_noms_by_ids


logger = logging.getLogger(__name__)

_SIREN_9_DIGITS = re.compile(r"^\d{9}$")
# ``\s`` is Unicode-aware: it also matches NBSP (U+00A0) and narrow NBSP (U+202F)
# that spreadsheets insert as thousands separators ("200 000 158").
_WHITESPACE = re.compile(r"\s+")
# A letter (Unicode word char that is neither a digit nor "_"): marks a header cell.
_HAS_LETTER = re.compile(r"[^\W\d_]")


# ---------------------------------------------------------------------------
# File-level checks
# ---------------------------------------------------------------------------


def extract_file_extension(filename: str | None) -> str:
    """Return the lowercased extension of ``filename`` (``""`` when absent).

    Only the last path segment is considered so a browser sending a full
    Windows path ("C:\\\\data\\\\sirens.CSV") still yields ``.csv``.
    """
    if not filename:
        return ""
    basename = re.split(r"[\\/]", filename)[-1]
    _, dot, extension = basename.rpartition(".")
    return f".{extension.lower()}" if dot and extension else ""


def validate_file_extension_or_raise(filename: str | None) -> str:
    """Return the extension when it is accepted, raise 415 otherwise."""
    extension = extract_file_extension(filename)
    if extension not in DECLARATION_OP_ENFANT_FICHIER_EXTENSIONS:
        raise DeclarationOpEnfantFichierFormatNonSupporteError(extension=extension)
    return extension


def validate_file_size_or_raise(size: int) -> None:
    """Raise 413 when the file is bigger than the configured limit."""
    if size > DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS:
        raise DeclarationOpEnfantFichierTropVolumineuxError(
            taille=size, max_taille=DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS
        )


def validate_xlsx_decompressed_size_or_raise(content: bytes) -> None:
    """Raise 413 when the .xlsx declares more decompressed bytes than the budget.

    The sum of the ``file_size`` declared in the zip directory is an upper bound
    of what openpyxl can read: :mod:`zipfile` truncates every entry at its
    declared size. A payload that is not a zip at all → 422, as in the parser.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            declared_size = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise DeclarationOpEnfantFichierIllisibleError(
            detail="fichier .xlsx invalide ou corrompu"
        ) from exc
    if declared_size > DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES:
        raise DeclarationOpEnfantFichierDecompresseTropVolumineuxError(
            taille=declared_size,
            max_taille=DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES,
        )


# ---------------------------------------------------------------------------
# Column A extraction
# ---------------------------------------------------------------------------


def render_cell(value: object) -> str:
    """Render a CSV / XLSX cell as the string the user would read.

    Spreadsheets store a numeric SIREN as ``int`` or ``float`` (``200000158.0``,
    or scientific notation that openpyxl already returns as a float): integral
    floats are rendered without decimals. Only the outer whitespace is stripped
    so an ignored value is reported as typed ("200 000 15").
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        # bool is an int subclass: keep "True"/"False" so it fails the format check.
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return repr(value)
    return str(value).strip()


def normalize_siren(raw: str) -> str:
    """Remove every whitespace character (spaces, tabs, NBSP) from a read value."""
    return _WHITESPACE.sub("", raw)


def _detect_csv_delimiter(text: str) -> str:
    """Use ``;`` when the first non-empty line contains one, ``,`` otherwise.

    A single-column file contains neither, so either delimiter works. This is
    more predictable than ``csv.Sniffer`` on one-column inputs.
    """
    for line in text.splitlines():
        if line.strip():
            return ";" if ";" in line else ","
    return ";"


def parse_column_a_csv(content: bytes) -> list[str]:
    """Return column A of a CSV file, one entry per physical row (empties kept).

    UTF-8 with or without BOM is expected; legacy cp1252 / latin-1 exports are
    decoded with latin-1 so a non-ASCII cell in another column never fails the
    whole file. Binary content disguised as .csv (NUL bytes) is rejected (422).
    """
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    if "\x00" in text:
        raise DeclarationOpEnfantFichierIllisibleError(
            detail="contenu binaire ou encodage non reconnu"
        )

    delimiter = _detect_csv_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        return [render_cell(row[0] if row else None) for row in reader]
    except csv.Error as exc:
        raise DeclarationOpEnfantFichierIllisibleError(
            detail=f"CSV invalide ({exc})"
        ) from exc


def parse_column_a_xlsx(content: bytes) -> list[str]:
    """Return column A of the first worksheet, one entry per row (empties kept).

    The declared decompressed size is checked first (413 beyond the budget).
    The workbook is opened in read-only streaming mode (``max_row`` and random
    access are unreliable there, so rows are iterated) with ``data_only=True``
    to read cached formula results. Any corrupt / non-xlsx payload → 422.
    """
    validate_xlsx_decompressed_size_or_raise(content)
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (
        zipfile.BadZipFile,
        InvalidFileException,
        KeyError,
        ValueError,
        OSError,
    ) as exc:
        raise DeclarationOpEnfantFichierIllisibleError(
            detail="fichier .xlsx invalide ou corrompu"
        ) from exc

    try:
        if not workbook.worksheets:
            return []
        worksheet = workbook.worksheets[0]
        return [
            render_cell(row[0] if row else None)
            for row in worksheet.iter_rows(min_col=1, max_col=1, values_only=True)
        ]
    finally:
        workbook.close()


def parse_column_a(extension: str, content: bytes) -> list[str]:
    """Dispatch column-A extraction on the (already validated) extension."""
    if extension == ".xlsx":
        return parse_column_a_xlsx(content)
    return parse_column_a_csv(content)


def drop_header_row(values: list[str]) -> list[str]:
    """Drop the first non-empty row when it looks like a header.

    The product spec expects a single column of SIRENs, optionally preceded by a
    header ("SIREN", "N° SIREN 2024"...). A header is recognized by the presence
    of at least one letter, so it is never reported as a malformed SIREN. A
    purely numeric first row, even malformed, is kept and classified normally so
    that no typed value is silently lost.
    """
    for index, value in enumerate(values):
        if not normalize_siren(value):
            continue
        if _HAS_LETTER.search(value):
            return values[:index] + values[index + 1 :]
        break
    return values


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@dataclass
class SirenFileAnalysis:
    """Outcome of the format pass over column A, before the DB lookup.

    Attributes:
        candidates: distinct 9-digit SIRENs, in order of first occurrence.
        first_index: row index of the first occurrence of each candidate.
        ignored_format: ``(row_index, read_value)`` of malformed lines, one per
            distinct read value.
        ignored_op_parent: ``(row_index, siren)`` when the OP lists itself.
        doublons: format-valid SIRENs present more than once in the file.
    """

    candidates: list[str] = field(default_factory=list)
    first_index: dict[str, int] = field(default_factory=dict)
    ignored_format: list[tuple[int, str]] = field(default_factory=list)
    ignored_op_parent: list[tuple[int, str]] = field(default_factory=list)
    doublons: list[str] = field(default_factory=list)


def analyze_siren_lines(values: list[str], op_id: str) -> SirenFileAnalysis:
    """Classify every value of column A by format (single pass, no DB).

    Empty values are skipped without being counted. The OP's own SIREN is
    ignored with motif ``op_parent`` (an OP cannot be its own child). Anything
    that is not exactly 9 digits once whitespace is removed is ignored with
    motif ``format_incorrect``. Lines are deduplicated: malformed lines by read
    value, valid SIRENs by normalized value.
    """
    analysis = SirenFileAnalysis()
    occurrences: dict[str, int] = {}
    seen_format: set[str] = set()
    seen_op_parent = False

    for index, read_value in enumerate(values):
        normalized = normalize_siren(read_value)
        if not normalized:
            continue

        if normalized == op_id:
            if not seen_op_parent:
                analysis.ignored_op_parent.append((index, normalized))
                seen_op_parent = True
            continue

        if not _SIREN_9_DIGITS.fullmatch(normalized):
            if read_value not in seen_format:
                analysis.ignored_format.append((index, read_value))
                seen_format.add(read_value)
            continue

        occurrences[normalized] = occurrences.get(normalized, 0) + 1
        if occurrences[normalized] == 1:
            analysis.candidates.append(normalized)
            analysis.first_index[normalized] = index

    analysis.doublons = [s for s in analysis.candidates if occurrences[s] > 1]
    return analysis


# ---------------------------------------------------------------------------
# Orchestration (read-only DB access)
# ---------------------------------------------------------------------------


async def validate_siren_file(
    db: AsyncSession,
    op_id: str,
    filename: str | None,
    content: bytes,
) -> DeclarationOpEnfantControleFichierResponse:
    """Check an uploaded SIREN file against the known collectivités.

    Args:
        db: Database session (read-only usage, nothing is committed).
        op_id: SIREN of the OP declaring its perimeter.
        filename: Uploaded file name, used for the extension.
        content: Raw file bytes (size already validated by the route).

    The OP's own SIREN and the SIRENs of its ancestors are ignored with motif
    ``op_parent``: none of them can become its child.

    Returns:
        Retained lines (SIREN + name), ignored lines (value + motif) and the
        SIRENs duplicated in the file.

    Raises:
        DeclarationOpEnfantFichierFormatNonSupporteError: extension not accepted.
        DeclarationOpEnfantFichierIllisibleError: file cannot be parsed.
    """
    extension = validate_file_extension_or_raise(filename)
    values = drop_header_row(parse_column_a(extension, content))
    analysis = analyze_siren_lines(values, op_id)

    # An ancestor declared as a child would close a cycle (IS-2159): it is
    # ignored like the OP itself, whether or not it is otherwise known.
    ancestors = await get_ancestor_ids(db, op_id) if analysis.candidates else set()
    candidates = [siren for siren in analysis.candidates if siren not in ancestors]

    noms = await get_op_noms_by_ids(db, candidates) if candidates else {}

    retenues = [
        DeclarationOpEnfantLigneRetenueResponse(siren=siren, raison_sociale=noms[siren])
        for siren in candidates
        if siren in noms
    ]

    ignorees_indexees: list[tuple[int, DeclarationOpEnfantLigneIgnoreeResponse]] = [
        (
            index,
            DeclarationOpEnfantLigneIgnoreeResponse(
                valeur=valeur, motif=DeclarationOpEnfantMotifEnum.format_incorrect
            ),
        )
        for index, valeur in analysis.ignored_format
    ]
    ignorees_indexees += [
        (
            index,
            DeclarationOpEnfantLigneIgnoreeResponse(
                valeur=siren, motif=DeclarationOpEnfantMotifEnum.op_parent
            ),
        )
        for index, siren in [
            *analysis.ignored_op_parent,
            *(
                (analysis.first_index[siren], siren)
                for siren in analysis.candidates
                if siren in ancestors
            ),
        ]
    ]
    ignorees_indexees += [
        (
            analysis.first_index[siren],
            DeclarationOpEnfantLigneIgnoreeResponse(
                valeur=siren, motif=DeclarationOpEnfantMotifEnum.introuvable
            ),
        )
        for siren in candidates
        if siren not in noms
    ]
    ignorees = [ligne for _, ligne in sorted(ignorees_indexees, key=lambda t: t[0])]

    logger.info(
        "SIREN file check for OP %s: %d retained, %d ignored, %d duplicates",
        op_id,
        len(retenues),
        len(ignorees),
        len(analysis.doublons),
    )

    return DeclarationOpEnfantControleFichierResponse(
        nb_lignes_retenues=len(retenues),
        lignes_retenues=retenues,
        nb_lignes_ignorees=len(ignorees),
        lignes_ignorees=ignorees,
        doublons=analysis.doublons,
    )
