"""Unit tests for the SIREN file check service (declaration_op_enfant_fichier)."""

import io
from unittest.mock import AsyncMock, patch
import zipfile

from openpyxl import Workbook
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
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
from app.services.declaration_op_enfant_fichier import (
    analyze_siren_lines,
    drop_header_row,
    extract_file_extension,
    normalize_siren,
    parse_column_a_csv,
    parse_column_a_xlsx,
    render_cell,
    validate_file_extension_or_raise,
    validate_file_size_or_raise,
    validate_siren_file,
    validate_xlsx_decompressed_size_or_raise,
)


MODULE = "app.services.declaration_op_enfant_fichier"
OP_ID = "243300316"


def _xlsx_bytes(
    column_a: list[object], second_sheet: list[object] | None = None
) -> bytes:
    """Build an in-memory .xlsx whose first sheet holds ``column_a`` in column A."""
    workbook = Workbook()
    sheet = workbook.active
    for row_number, value in enumerate(column_a, start=1):
        sheet.cell(row=row_number, column=1, value=value)
    if second_sheet is not None:
        other = workbook.create_sheet("autre")
        for row_number, value in enumerate(second_sheet, start=1):
            other.cell(row=row_number, column=1, value=value)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _zip_bomb_xlsx(decompressed_size: int) -> bytes:
    """Build a tiny .xlsx-shaped zip whose sheet declares ``decompressed_size`` bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/worksheets/sheet1.xml", b"0" * decompressed_size)
    return buffer.getvalue()


def _declared_decompressed_size(content: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return sum(info.file_size for info in archive.infolist())


class TestFileExtension:
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            ("sirens.csv", ".csv"),
            ("SIRENS.CSV", ".csv"),
            ("liste.Xlsx", ".xlsx"),
            ("export.final.xlsx", ".xlsx"),
            ("C:\\data\\liste.CSV", ".csv"),
            ("/tmp/liste.csv", ".csv"),
            ("sansextension", ""),
            ("", ""),
            (None, ""),
        ],
    )
    def test_extract_file_extension_returns_lowercased_suffix(self, filename, expected):
        assert extract_file_extension(filename) == expected

    @pytest.mark.parametrize("filename", ["liste.csv", "liste.XLSX"])
    def test_validate_file_extension_with_accepted_format_returns_extension(
        self, filename
    ):
        assert validate_file_extension_or_raise(filename) in {".csv", ".xlsx"}

    @pytest.mark.parametrize("filename", ["liste.pdf", "liste.xls", "liste", None])
    def test_validate_file_extension_with_other_format_raises_415(self, filename):
        with pytest.raises(DeclarationOpEnfantFichierFormatNonSupporteError) as exc:
            validate_file_extension_or_raise(filename)
        assert exc.value.status_code == 415


class TestFileSize:
    def test_validate_file_size_at_limit_passes(self):
        validate_file_size_or_raise(DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS)

    def test_validate_file_size_above_limit_raises_413_with_both_sizes(self):
        size = DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS + 1
        with pytest.raises(DeclarationOpEnfantFichierTropVolumineuxError) as exc:
            validate_file_size_or_raise(size)
        assert exc.value.status_code == 413
        assert str(size) in exc.value.message
        assert str(DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS) in exc.value.message


class TestXlsxDecompressedSize:
    def test_zip_bomb_is_small_but_declares_more_than_the_budget(self):
        content = _zip_bomb_xlsx(
            DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES + 1
        )
        assert len(content) < DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS

    def test_validate_decompressed_size_above_budget_raises_413_with_both_sizes(self):
        declared = DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES + 1
        with pytest.raises(
            DeclarationOpEnfantFichierDecompresseTropVolumineuxError
        ) as exc:
            validate_xlsx_decompressed_size_or_raise(_zip_bomb_xlsx(declared))
        assert exc.value.status_code == 413
        assert str(declared) in exc.value.message
        assert str(DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES) in (
            exc.value.message
        )

    def test_validate_decompressed_size_at_budget_passes(self, monkeypatch):
        content = _xlsx_bytes(["200000158"])
        declared = _declared_decompressed_size(content)
        monkeypatch.setattr(
            f"{MODULE}.DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES", declared
        )
        validate_xlsx_decompressed_size_or_raise(content)

    def test_validate_decompressed_size_one_byte_above_budget_raises_413(
        self, monkeypatch
    ):
        content = _xlsx_bytes(["200000158"])
        declared = _declared_decompressed_size(content)
        monkeypatch.setattr(
            f"{MODULE}.DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES",
            declared - 1,
        )
        with pytest.raises(DeclarationOpEnfantFichierDecompresseTropVolumineuxError):
            validate_xlsx_decompressed_size_or_raise(content)

    @pytest.mark.parametrize("content", [b"not a zip", b""])
    def test_validate_decompressed_size_with_non_zip_raises_422(self, content):
        with pytest.raises(DeclarationOpEnfantFichierIllisibleError) as exc:
            validate_xlsx_decompressed_size_or_raise(content)
        assert exc.value.status_code == 422


class TestRenderCell:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (None, ""),
            (200000158, "200000158"),
            (200000158.0, "200000158"),
            (200000158.5, "200000158.5"),
            (True, "True"),
            ("  200 000 158  ", "200 000 158"),
            ("\u00a0200\u00a0000\u00a0158\u00a0", "200\u00a0000\u00a0158"),
        ],
    )
    def test_render_cell_renders_value_as_read(self, value, expected):
        assert render_cell(value) == expected


class TestNormalizeSiren:
    @pytest.mark.parametrize(
        "raw",
        [
            "200 000 158",
            "200\t000\t158",
            "200\u00a0000\u00a0158",
            "200\u202f000\u202f158",
            " 2 0 0 0 0 0 1 5 8 ",
        ],
    )
    def test_normalize_siren_removes_every_whitespace(self, raw):
        assert normalize_siren(raw) == "200000158"


class TestParseColumnACsv:
    def test_parse_csv_with_bom_and_crlf_returns_column_a(self):
        content = b"\xef\xbb\xbfSIREN\r\n200000158\r\n\r\n214900015\r\n"
        assert parse_column_a_csv(content) == ["SIREN", "200000158", "", "214900015"]

    def test_parse_csv_with_semicolon_and_three_columns_keeps_first(self):
        content = b"SIREN;Nom;Code\n200000158;CA Saumur;49\n;;\n"
        assert parse_column_a_csv(content) == ["SIREN", "200000158", ""]

    def test_parse_csv_with_comma_and_quoted_cells_keeps_first(self):
        content = b'"200 000 158","Mairie, centre"\n"214900015","Allonnes"\n'
        assert parse_column_a_csv(content) == ["200 000 158", "214900015"]

    def test_parse_csv_with_cp1252_bytes_does_not_raise(self):
        content = "200000158;Mairie d'Évian\n".encode("cp1252")
        assert parse_column_a_csv(content) == ["200000158"]

    def test_parse_csv_with_nul_bytes_raises_422(self):
        with pytest.raises(DeclarationOpEnfantFichierIllisibleError) as exc:
            parse_column_a_csv(b"2000\x0000158\n")
        assert exc.value.status_code == 422

    def test_parse_csv_empty_file_returns_empty_list(self):
        assert parse_column_a_csv(b"") == []


class TestParseColumnAXlsx:
    def test_parse_xlsx_renders_header_numbers_and_strings(self):
        content = _xlsx_bytes(
            ["SIREN", 200000158, 214900015.0, " 200 000 158 ", None, "21490001500012"]
        )
        assert parse_column_a_xlsx(content) == [
            "SIREN",
            "200000158",
            "214900015",
            "200 000 158",
            "",
            "21490001500012",
        ]

    def test_parse_xlsx_reads_only_first_sheet(self):
        content = _xlsx_bytes(["200000158"], second_sheet=["999999999"])
        assert parse_column_a_xlsx(content) == ["200000158"]

    def test_parse_xlsx_with_empty_workbook_returns_no_values(self):
        values = parse_column_a_xlsx(_xlsx_bytes([]))
        assert all(v == "" for v in values)

    @pytest.mark.parametrize("content", [b"not a zip", b"SIREN\n200000158\n", b""])
    def test_parse_xlsx_with_invalid_content_raises_422(self, content):
        with pytest.raises(DeclarationOpEnfantFichierIllisibleError) as exc:
            parse_column_a_xlsx(content)
        assert exc.value.status_code == 422

    def test_parse_xlsx_with_zip_bomb_raises_413_before_opening_the_workbook(self):
        # The archive is not a valid workbook: reaching openpyxl would give a 422,
        # so a 413 proves the decompressed-size check ran first.
        content = _zip_bomb_xlsx(
            DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES + 1
        )
        with pytest.raises(DeclarationOpEnfantFichierDecompresseTropVolumineuxError):
            parse_column_a_xlsx(content)


class TestDropHeaderRow:
    @pytest.mark.parametrize(
        "header", ["SIREN", "Siren 2024", "N° SIREN", "Code SIREN v2", "siren;nom"]
    )
    def test_drop_header_row_removes_first_row_containing_letters(self, header):
        assert drop_header_row([header, "200000158"]) == ["200000158"]

    def test_drop_header_row_removes_header_after_blank_rows(self):
        assert drop_header_row(["", "  ", "SIREN", "200000158"]) == [
            "",
            "  ",
            "200000158",
        ]

    def test_drop_header_row_keeps_first_row_with_valid_siren(self):
        assert drop_header_row(["200000158", "214900015"]) == [
            "200000158",
            "214900015",
        ]

    def test_drop_header_row_keeps_numeric_malformed_first_row(self):
        assert drop_header_row(["2000001", "200000158"]) == ["2000001", "200000158"]

    def test_drop_header_row_on_empty_or_blank_list_returns_it_unchanged(self):
        assert drop_header_row([]) == []
        assert drop_header_row(["", ""]) == ["", ""]


class TestAnalyzeSirenLines:
    def test_analyze_with_valid_and_eight_digit_values_splits_them(self):
        valid = [f"2000{n:05d}" for n in range(38)]
        invalid = [f"1000{n:04d}" for n in range(4)]
        analysis = analyze_siren_lines(valid + invalid, OP_ID)
        assert analysis.candidates == valid
        assert [v for _, v in analysis.ignored_format] == invalid
        assert analysis.doublons == []

    def test_analyze_with_spaced_duplicate_retains_once_and_lists_doublon(self):
        analysis = analyze_siren_lines(["200 000 158", "200000158"], OP_ID)
        assert analysis.candidates == ["200000158"]
        assert analysis.doublons == ["200000158"]
        assert analysis.ignored_format == []

    def test_analyze_with_same_invalid_value_twice_ignores_once(self):
        analysis = analyze_siren_lines(["2000001", "2000001"], OP_ID)
        assert analysis.ignored_format == [(0, "2000001")]

    @pytest.mark.parametrize(
        "value", ["21490001500012", "U12345678", "200000158.5", "abc", "2000001"]
    )
    def test_analyze_with_non_nine_digit_value_flags_format(self, value):
        analysis = analyze_siren_lines([value], OP_ID)
        assert analysis.candidates == []
        assert analysis.ignored_format == [(0, value)]

    def test_analyze_with_op_own_siren_flags_op_parent_once(self):
        analysis = analyze_siren_lines([OP_ID, "243 300 316", "200000158"], OP_ID)
        assert analysis.ignored_op_parent == [(0, OP_ID)]
        assert analysis.candidates == ["200000158"]

    def test_analyze_skips_empty_values_and_keeps_order(self):
        analysis = analyze_siren_lines(["", "214900015", "   ", "200000158"], OP_ID)
        assert analysis.candidates == ["214900015", "200000158"]
        assert analysis.first_index == {"214900015": 1, "200000158": 3}


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture(autouse=True)
def mock_ancestor_ids():
    """The checked OP has no ancestor unless a test says otherwise (IS-2159)."""
    with patch(f"{MODULE}.get_ancestor_ids", new=AsyncMock(return_value=set())) as m:
        yield m


@pytest.mark.asyncio
async def test_validate_siren_file_with_ancestors_flags_op_parent(
    mock_db, mock_ancestor_ids
):
    """
    GIVEN a CSV listing a known SIREN, the parent of the OP (twice) and its
          grand-parent, the two ancestors being known collectivités
    WHEN validate_siren_file is called
    THEN the ancestors are ignored with motif op_parent at their first file
         position, never looked up nor retained, and only the known SIREN stays.
    """
    mock_ancestor_ids.return_value = {"222000222", "333000333"}
    content = b"222000222\n200000158\n333000333\n222000222\n"
    with patch(
        f"{MODULE}.get_op_noms_by_ids",
        new=AsyncMock(return_value={"200000158": "CA Saumur Val de Loire"}),
    ) as lookup:
        result = await validate_siren_file(mock_db, OP_ID, "liste.csv", content)

    mock_ancestor_ids.assert_awaited_once_with(mock_db, OP_ID)
    lookup.assert_awaited_once_with(mock_db, ["200000158"])
    assert [line.siren for line in result.lignes_retenues] == ["200000158"]
    assert [(line.valeur, line.motif) for line in result.lignes_ignorees] == [
        ("222000222", DeclarationOpEnfantMotifEnum.op_parent),
        ("333000333", DeclarationOpEnfantMotifEnum.op_parent),
    ]
    assert result.nb_lignes_ignorees == 2


@pytest.mark.asyncio
async def test_validate_siren_file_splits_retained_and_ignored_in_file_order(mock_db):
    """
    GIVEN a CSV mixing a known SIREN, a malformed value, an unknown SIREN and the OP
    WHEN validate_siren_file is called with a DB returning only the known SIREN
    THEN retained holds the known SIREN with its name, ignored lines are sorted by
         file position with the right motif, and counts match the lists.
    """
    content = b"SIREN\n200000158\n2000001\n576385284\n243300316\n200 000 158\n"
    with patch(
        f"{MODULE}.get_op_noms_by_ids",
        new=AsyncMock(return_value={"200000158": "CA Saumur Val de Loire"}),
    ) as lookup:
        result = await validate_siren_file(mock_db, OP_ID, "liste.csv", content)

    lookup.assert_awaited_once()
    assert result.nb_lignes_retenues == 1
    assert result.lignes_retenues[0].siren == "200000158"
    assert result.lignes_retenues[0].raison_sociale == "CA Saumur Val de Loire"
    assert result.nb_lignes_ignorees == 3
    assert [(line.valeur, line.motif) for line in result.lignes_ignorees] == [
        ("2000001", DeclarationOpEnfantMotifEnum.format_incorrect),
        ("576385284", DeclarationOpEnfantMotifEnum.introuvable),
        ("243300316", DeclarationOpEnfantMotifEnum.op_parent),
    ]
    assert result.doublons == ["200000158"]
    mock_db.commit.assert_not_awaited()
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_validate_siren_file_with_no_valid_line_skips_lookup(mock_db):
    """
    GIVEN a file holding only a header
    WHEN validate_siren_file is called
    THEN all lists are empty, counts are 0 and the DB is never queried.
    """
    with patch(f"{MODULE}.get_op_noms_by_ids", new=AsyncMock()) as lookup:
        result = await validate_siren_file(mock_db, OP_ID, "liste.csv", b"SIREN\n")

    lookup.assert_not_awaited()
    assert result.nb_lignes_retenues == 0
    assert result.lignes_retenues == []
    assert result.nb_lignes_ignorees == 0
    assert result.lignes_ignorees == []
    assert result.doublons == []


@pytest.mark.asyncio
async def test_validate_siren_file_with_unsupported_extension_raises_415(mock_db):
    with pytest.raises(DeclarationOpEnfantFichierFormatNonSupporteError):
        await validate_siren_file(mock_db, OP_ID, "liste.pdf", b"%PDF-1.4")
