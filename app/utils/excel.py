"""Excel export utilities.

- ``export_to_excel``: v2 sites & batiments export (IS-948), a workbook with
  two sheets — "Sites et bâtiments" (1 row per batiment, site columns
  repeated) and "Guide d'utilisation" (read-only user guide).
- ``export_rows_to_simple_excel``: plain single-sheet listing export
  (e.g. users export, IS-1549).
"""

from collections.abc import Callable
from datetime import date, datetime
from io import BytesIO
import re
import unicodedata
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.constants.site_export import (
    EXPORT_HEADERS,
    HEADER_SURFACE_SITE,
    INTERNAL_HAS_MISSING_SURFACES,
    INTERNAL_KEYS,
    INTERNAL_SITE_UUID,
    SiteRange,
)
from app.constants.user_export import EXPORT_TIMEZONE
from app.utils.csv_injection import escape_excel_formula


# --- Constants --------------------------------------------------------------

DATA_SHEET_TITLE = "Sites et bâtiments"
GUIDE_SHEET_TITLE = "Guide d'utilisation"


# Headers split: site block (cols A→F) in dark blue, batiment block (G→N) in dark green
HEADER_SITE_FILL = "3B608D"  # theme:4 (accent1 #4F81BD) tinted -0.25
HEADER_BATIMENT_FILL = "748C42"  # theme:6 (accent3 #9BBB59) tinted -0.25
HEADER_FONT_COLOR = "FFFFFF"
# Data rows: alternate between (light blue + light green) and (white + white)
ROW_SITE_FILL_LIGHT = "DBE5F1"  # theme:4 tinted +0.80
ROW_BATIMENT_FILL_LIGHT = "EBF1DD"  # theme:6 tinted +0.80
ROW_NEUTRAL_FILL = "FFFFFF"

# Guide sheet palette (extracted verbatim from the spec attachment
# retravail_export_excel.xlsx, sheet "Guide d'utilisation")
GUIDE_FONT_NAME = "Arial"
GUIDE_TITLE_FILL = "1F4E79"  # bleu marine — titre A1
GUIDE_SECTION_FILL = "2E75B6"  # bleu médium — bandeaux sections
GUIDE_TABLE_HEADER_FILL = "4472C4"  # bleu — en-tête table
GUIDE_SUBSECTION_FILL = "D9E1F2"  # bleu très pâle — sous-sections
GUIDE_SUBSECTION_FONT = "1F4E79"  # texte sous-sections + FAQ questions
GUIDE_COL_SITE_FONT = "4F81BD"  # bleu (theme accent1) — libellés cols A→F
GUIDE_COL_BATIMENT_FONT = "748C42"  # vert assombri (theme accent3 -25%) — cols G→N
GUIDE_HYPERLINK_FONT = "0000FF"  # bleu hyperlien — liens "Besoin d'aide"
GUIDE_BORDER_DARK = "000000"  # contour extérieur des blocs (noir thin)
GUIDE_BORDER_GRID = "CCCCCC"  # quadrillage intérieur de la table détail (gris clair)

# Hyperliens du bloc "Besoin d'aide ?" du guide
GUIDE_FAQ_URL = "https://actee-fnccr.gitbook.io/ipper-faq"
GUIDE_FAQ_CELL = "A45"
GUIDE_CONTACT_EMAIL = "contact@ipper.fr"
GUIDE_CONTACT_CELL = "A46"
# Préremplissage du mailto pour cadrer la demande utilisateur dès le clic
GUIDE_CONTACT_SUBJECT = "IPPER - Demande membre"
GUIDE_CONTACT_BODY = (
    "Bonjour,\n\n"
    "Je vous contacte concernant l'utilisation de la plateforme IPPER.\n\n"
    "Ma question / demande / problématique porte sur :\n"
    "[merci de supprimer la ou les mentions inutiles]\n\n"
    "• la compréhension du projet IPPER\n\n"
    "• l'utilisation de la plateforme / un bug rencontré\n\n"
    "• une suggestion d'amélioration\n\n\n"
    "Précision de ma demande :\n"
    "[merci de détailler votre demande et, si besoin, d'ajouter une capture d'écran]\n\n\n"
    "Informations utiles pour le traitement de votre demande :\n"
    "Nom / Prénom :\n"
    "Collectivité / organisme :\n"
    "N° SIREN :\n\n\n"
    "Merci par avance pour votre retour.\n\n"
    "Cordialement"
)

# Guide layout: row ranges of each contoured block (1-indexed worksheet rows)
# Bloc "intro" (A1:D3): titre + 2 paragraphes
GUIDE_INTRO_FIRST_ROW = 1
GUIDE_INTRO_LAST_ROW = 3
# Bloc "structure" (A5:D11): section + 2 sous-sections + leurs paragraphes
GUIDE_STRUCTURE_FIRST_ROW = 5
GUIDE_STRUCTURE_LAST_ROW = 11
# Section header "DÉTAIL DES COLONNES" (A13)
GUIDE_DETAIL_HEADER_ROW = 13
# Table "DÉTAIL DES COLONNES" body (rows 14..28: header + 14 columns A→N)
GUIDE_DETAIL_TABLE_FIRST_ROW = 14
GUIDE_DETAIL_TABLE_LAST_ROW = 28
# Guide sheet is laid out on columns A→D
GUIDE_FIRST_COL = 1
GUIDE_LAST_COL = 4

SURFACE_MANQUANTE_COMMENT_TEXT = "Surface(s) bâtiment manquante(s)"
COMMENT_AUTHOR = "IPPER"

EXPORT_FILENAME_PREFIX = "export_sites"
EXPORT_DATE_FORMAT = "%d-%m-%Y"
PDL_EXPORT_FILENAME_PREFIX = "IPPER_PDL"
# Display format of the date cells (Excel syntax)
EXCEL_DATE_FORMAT = "DD/MM/YYYY"
# Ligatures not handled by NFKD (Unicode keeps them as single code points).
# We translate them to their ASCII equivalent before normalization so e.g.
# "Sœur Emmanuelle" yields "soeur-emmanuelle" instead of "sur-emmanuelle".
FILENAME_LIGATURE_MAP = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})

DEFAULT_COLUMN_WIDTH_MAX = 50
DEFAULT_COLUMN_WIDTH_PADDING = 3
HEADER_ROW_HEIGHT = 30


# --- Public API -------------------------------------------------------------


def export_to_excel(rows: list[dict]) -> BytesIO:
    """Build the v2 Excel export from pre-built rows.

    Args:
        rows: rows produced by ``build_export_rows``. Each row carries the
            14 display columns plus internal grouping markers used here.
    """
    safe_rows = [_sanitize_row(row) for row in rows]
    site_ranges = compute_site_ranges(rows)

    wb = Workbook()
    # The default first sheet becomes the data sheet, but we want the guide
    # to be the first one shown when the user opens the file.
    data_ws = wb.active
    data_ws.title = DATA_SHEET_TITLE
    _write_data_sheet(data_ws, safe_rows, site_ranges)

    guide_ws = wb.create_sheet(title=GUIDE_SHEET_TITLE, index=0)
    _build_guide_sheet(guide_ws)
    wb.active = 0

    buffer = BytesIO()
    wb.save(buffer)
    wb.close()
    buffer.seek(0)
    return buffer


def _slugify_op_name(op_name: str | None) -> str:
    """Turn an OP name into an ASCII filename part, ``organisme`` when empty.

    Accented characters are stripped of their diacritics via NFKD
    normalization so e.g. "Saint-Étienne" yields "saint-etienne" and not
    "saint-tienne".
    """
    name = (op_name or "organisme").strip().translate(FILENAME_LIGATURE_MAP)
    # NFKD decomposes characters like "É" into "E" + combining acute accent;
    # we then drop combining marks (Mn) so only the base ASCII letter remains.
    ascii_name = "".join(
        char
        for char in unicodedata.normalize("NFKD", name)
        if not unicodedata.combining(char)
    )
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-") or "organisme"


def make_excel_filename(op_name: str | None) -> str:
    """Build the v2 filename ``export_sites_{op-slug}_{DD-MM-YYYY}.xlsx``."""
    return make_export_filename(f"{EXPORT_FILENAME_PREFIX}_{_slugify_op_name(op_name)}")


def make_pdl_export_filename(op_name: str | None) -> str:
    """Build the filename ``IPPER_PDL_{op-slug}_{YYYY-MM-DD}.xlsx`` (Paris day)."""
    today = datetime.now(EXPORT_TIMEZONE).date().isoformat()
    return f"{PDL_EXPORT_FILENAME_PREFIX}_{_slugify_op_name(op_name)}_{today}.xlsx"


def make_export_filename(prefix: str) -> str:
    """Build a dated export filename ``{prefix}_{DD-MM-YYYY}.xlsx``."""
    today = datetime.now().strftime(EXPORT_DATE_FORMAT)
    return f"{prefix}_{today}.xlsx"


def export_rows_to_simple_excel(
    rows: list[dict], headers: list[str], sheet_title: str
) -> BytesIO:
    """Build a plain single-sheet workbook from flat rows (IS-1549).

    Unlike ``export_to_excel`` (sites-specific: guide sheet, per-site
    styling), this writes a simple listing: bold header row, auto column
    widths, frozen header. Every cell is passed through
    ``escape_excel_formula`` to neutralize formula injection.
    """
    safe_rows = [
        {header: escape_excel_formula(row.get(header)) for header in headers}
        for row in rows
    ]

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title

    header_fill = PatternFill(
        start_color=HEADER_SITE_FILL, end_color=HEADER_SITE_FILL, fill_type="solid"
    )
    _write_headers(ws, headers, lambda _: header_fill)
    _write_rows(ws, safe_rows, headers)
    _apply_column_widths(ws, safe_rows, headers)
    ws.freeze_panes = "A2"

    buffer = BytesIO()
    wb.save(buffer)
    wb.close()
    buffer.seek(0)
    return buffer


# --- Internals: data sheet --------------------------------------------------


def compute_site_ranges(rows: list[dict]) -> list[SiteRange]:
    """Compute the worksheet row ranges occupied by each site.

    Rows are written starting at worksheet row 2 (header on row 1). This is
    indexing logic specific to the worksheet, hence its home in the Excel
    renderer rather than in the service layer.
    """
    ranges: list[SiteRange] = []
    if not rows:
        return ranges

    header_offset = 2  # worksheet rows are 1-indexed, row 1 is the header
    block_start_idx = 0
    current_uuid = rows[0][INTERNAL_SITE_UUID]
    current_missing = rows[0][INTERNAL_HAS_MISSING_SURFACES]

    def _emit(start_idx: int, end_idx: int) -> SiteRange:
        return SiteRange(
            site_uuid=current_uuid,
            first_row=start_idx + header_offset,
            last_row=end_idx + header_offset,
            has_missing_surfaces=current_missing,
        )

    for idx in range(1, len(rows)):
        uuid = rows[idx][INTERNAL_SITE_UUID]
        if uuid != current_uuid:
            ranges.append(_emit(block_start_idx, idx - 1))
            block_start_idx = idx
            current_uuid = uuid
            current_missing = rows[idx][INTERNAL_HAS_MISSING_SURFACES]

    ranges.append(_emit(block_start_idx, len(rows) - 1))
    return ranges


def _sanitize_row(row: dict) -> dict:
    """Strip internal markers and neutralize formula-trigger values."""
    return {
        key: escape_excel_formula(value)
        for key, value in row.items()
        if key not in INTERNAL_KEYS
    }


def _write_data_sheet(
    ws: Worksheet, rows: list[dict], site_ranges: list[SiteRange]
) -> None:
    _write_headers(ws, EXPORT_HEADERS, _site_header_fill_for_col)
    _write_rows(ws, rows, EXPORT_HEADERS)
    _apply_column_widths(ws, rows, EXPORT_HEADERS)
    _apply_site_block_styling(ws, site_ranges)
    _apply_surface_manquante_comments(ws, site_ranges)
    ws.freeze_panes = "A2"


def _site_header_fill_for_col(col_idx: int) -> PatternFill:
    """Site columns (A→F) are dark blue, batiment columns (G→N) dark green."""
    color = (
        HEADER_SITE_FILL
        if col_idx <= _surface_site_column_index()
        else HEADER_BATIMENT_FILL
    )
    return PatternFill(start_color=color, end_color=color, fill_type="solid")


def _write_headers(
    ws: Worksheet, headers: list[str], fill_for_col: Callable[[int], PatternFill]
) -> None:
    """Write the header row, with the fill chosen per column by the caller."""
    header_font = Font(bold=True, color=HEADER_FONT_COLOR)
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = fill_for_col(col_idx)
        cell.font = header_font
        cell.alignment = header_align
    ws.row_dimensions[1].height = HEADER_ROW_HEIGHT


def _write_rows(ws: Worksheet, rows: list[dict], headers: list[str]) -> None:
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, header in enumerate(headers, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=row.get(header))
            if isinstance(cell.value, date):
                cell.number_format = EXCEL_DATE_FORMAT


def _apply_column_widths(ws: Worksheet, rows: list[dict], headers: list[str]) -> None:
    for col_idx, header in enumerate(headers, start=1):
        column_max = max(
            (_longest_line(row.get(header)) for row in rows),
            default=0,
        )
        max_len = max(column_max, len(header))
        width = min(max_len + DEFAULT_COLUMN_WIDTH_PADDING, DEFAULT_COLUMN_WIDTH_MAX)
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def _longest_line(value: object) -> int:
    if value is None:
        return 0
    text = str(value)
    return max((len(line) for line in text.split("\n")), default=0)


def _apply_site_block_styling(ws: Worksheet, site_ranges: list[SiteRange]) -> None:
    """Color and frame the data area.

    Color pattern:
    - Even-indexed sites (0, 2, …): light blue on site cols (A→F),
      light green on batiment cols (G→N).
    - Odd-indexed sites: plain white on every column.

    Site values are repeated on every batiment row (no vertical merge), so
    that Excel native sort, filter, and pivot tables work on the export.
    The change of fill color between consecutive site groups provides the
    visual separation.
    """
    cell_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    num_columns = len(EXPORT_HEADERS)
    last_site_col = _surface_site_column_index()

    site_fill_light = PatternFill(
        start_color=ROW_SITE_FILL_LIGHT,
        end_color=ROW_SITE_FILL_LIGHT,
        fill_type="solid",
    )
    batiment_fill_light = PatternFill(
        start_color=ROW_BATIMENT_FILL_LIGHT,
        end_color=ROW_BATIMENT_FILL_LIGHT,
        fill_type="solid",
    )
    neutral_fill = PatternFill(
        start_color=ROW_NEUTRAL_FILL,
        end_color=ROW_NEUTRAL_FILL,
        fill_type="solid",
    )

    for idx, site_range in enumerate(site_ranges):
        is_colored_block = idx % 2 == 0
        site_fill = site_fill_light if is_colored_block else neutral_fill
        batiment_fill = batiment_fill_light if is_colored_block else neutral_fill

        for row in range(site_range.first_row, site_range.last_row + 1):
            for col in range(1, num_columns + 1):
                cell = ws.cell(row=row, column=col)
                cell.fill = site_fill if col <= last_site_col else batiment_fill
                cell.alignment = cell_align

    # Thin black contour around the whole data area (header + body)
    if site_ranges:
        last_data_row = site_ranges[-1].last_row
        thin = Side(border_style="thin", color="000000")
        _draw_rectangle_border(
            ws,
            first_row=1,
            last_row=last_data_row,
            first_col=1,
            last_col=num_columns,
            side=thin,
        )


def _surface_site_column_index() -> int:
    """1-indexed position of the 'Surface totale site (m²)' column."""
    return EXPORT_HEADERS.index(HEADER_SURFACE_SITE) + 1


def _apply_surface_manquante_comments(
    ws: Worksheet, site_ranges: list[SiteRange]
) -> None:
    """Attach a cell comment on the first F cell of each site missing surfaces."""
    surface_col = _surface_site_column_index()
    for site_range in site_ranges:
        if not site_range.has_missing_surfaces:
            continue
        cell = ws.cell(row=site_range.first_row, column=surface_col)
        cell.comment = Comment(SURFACE_MANQUANTE_COMMENT_TEXT, COMMENT_AUTHOR)


# --- Internals: guide sheet -------------------------------------------------

# Each entry: (coordinate, text, style_key, merge_range_or_None).
# ``style_key`` is interpreted by ``_apply_guide_style``.
# ``merge_range`` (e.g. "A1:D1") triggers a horizontal merge across the row.
GUIDE_CONTENT: list[tuple[str, str, str | None, str | None]] = [
    # --- Title ---
    ("A1", "GUIDE D'UTILISATION - Export Sites et Bâtiments", "title", "A1:D1"),
    (
        "A2",
        "Ce fichier contient la liste de tous les sites et leurs bâtiments.",
        "paragraph_centered",
        "A2:D2",
    ),
    ("A3", "👉 1 ligne = 1 bâtiment", "paragraph_centered", "A3:D3"),
    # --- Section: Structure ---
    ("A5", "STRUCTURE DU FICHIER", "section_band", "A5:D5"),
    (
        "A6",
        "COLONNES A à F : INFORMATIONS DU SITE",
        "subsection_band",
        "A6:D6",
    ),
    (
        "A7",
        "Ces informations sont répétées sur chaque ligne bâtiment du même site",
        "paragraph_italic",
        "A7:D7",
    ),
    (
        "A9",
        "COLONNES G à N : INFORMATIONS DU BÂTIMENT",
        "subsection_band",
        "A9:D9",
    ),
    (
        "A10",
        "Ces informations sont propres à chaque bâtiment",
        "paragraph_italic",
        "A10:D10",
    ),
    # --- Section: Column details ---
    ("A13", "DÉTAIL DES COLONNES", "section_band", "A13:D13"),
    # Table header
    ("A14", "Col.", "table_header", None),
    ("B14", "Nom de la colonne", "table_header", None),
    ("C14", "Que contient cette colonne ?", "table_header", None),
    ("D14", "Remarques", "table_header", None),
    # Table body — site block (cols A→F use site palette)
    ("A15", "A", "col_site_letter", None),
    ("B15", "Nom du site", "col_site_name", None),
    ("C15", "Nom du site tel qu'affiché dans la plateforme", None, None),
    ("D15", "Peut être vide si le site n'a pas de nom", None, None),
    ("A16", "B", "col_site_letter", None),
    ("B16", "Commune", "col_site_name", None),
    ("C16", "Ville du site (extraite de l'adresse)", None, None),
    ("A17", "C", "col_site_letter", None),
    ("B17", "Adresse du site", "col_site_name", None),
    ("C17", "Adresse principale du site", None, None),
    ("A18", "D", "col_site_letter", None),
    ("B18", "Parcelle(s) cadastrale(s)", "col_site_name", None),
    ("C18", "Numéro de la (des) parcelle(s) cadastrale(s) du site", None, None),
    ("A19", "E", "col_site_letter", None),
    ("B19", "Usage principal site", "col_site_name", None),
    ("C19", "Usage majoritaire du site", None, None),
    ("A20", "F", "col_site_letter", None),
    ("B20", "Surface totale site (m²)", "col_site_name", None),
    ("C20", "SOMME des surfaces de tous les bâtiments du site", None, None),
    ("D20", "⚠️ Identique sur toutes les lignes du même site", None, None),
    # Table body — batiment block (cols G→N use batiment palette)
    ("A21", "G", "col_batiment_letter", None),
    ("B21", "Nom du bâtiment", "col_batiment_name", None),
    ("C21", "Nom du bâtiment", None, None),
    ("A22", "H", "col_batiment_letter", None),
    ("B22", "Adresse bâtiment", "col_batiment_name", None),
    ("C22", "Adresse spécifique du bâtiment", None, None),
    ("A23", "I", "col_batiment_letter", None),
    ("B23", "Année de construction", "col_batiment_name", None),
    ("C23", "Année de construction du bâtiment", None, None),
    ("A24", "J", "col_batiment_letter", None),
    ("B24", "Surface bâtiment (m²)", "col_batiment_name", None),
    ("C24", "Surface de ce bâtiment uniquement", None, None),
    ("D24", "⚠️ Différent de la surface totale site", None, None),
    ("A25", "K", "col_batiment_letter", None),
    ("B25", "RNBs", "col_batiment_name", None),
    ("C25", "Référentiel National des Bâtiments (codes officiels)", None, None),
    ("D25", "Peut contenir plusieurs RNBs (1 par ligne dans la cellule)", None, None),
    ("A26", "L", "col_batiment_letter", None),
    ("B26", "Usage du bâtiment", "col_batiment_name", None),
    ("C26", "Usage spécifique de ce bâtiment", None, None),
    ("A27", "M", "col_batiment_letter", None),
    ("B27", "Occupant principal", "col_batiment_name", None),
    ("C27", "Organisme ou service occupant principal", None, None),
    ("A28", "N", "col_batiment_letter", None),
    ("B28", "Propriétaire", "col_batiment_name", None),
    ("C28", "Propriétaire du bâtiment", None, None),
    # --- Section: FAQ ---
    ("A30", "QUESTIONS FRÉQUENTES", "section_band", "A30:D30"),
    (
        "A31",
        "Q : Pourquoi les informations liées à un site sont répétées (colonnes A à F) ?",
        "faq_question",
        "A31:D31",
    ),
    (
        "A32",
        "R : Car 1 ligne = 1 bâtiment. Un site peut avoir plusieurs bâtiments,"
        " donc les informations du site sont répétées sur chaque ligne bâtiment.",
        "faq_answer",
        "A32:D32",
    ),
    (
        "A34",
        "Q : Pourquoi certaines cellules sont vides ?",
        "faq_question",
        "A34:D34",
    ),
    (
        "A35",
        "R : Une cellule vide indique une information non renseignée dans la"
        " plateforme IPPER. Pour compléter ces données, modifiez directement la"
        " fiche concernée dans IPPER.",
        "faq_answer",
        "A35:D35",
    ),
    (
        "A37",
        'Q : La colonne "RNBs" contient plusieurs valeurs dans une cellule ?',
        "faq_question",
        "A37:D37",
    ),
    (
        "A38",
        "R : Oui, c'est normal. Un bâtiment peut avoir plusieurs codes RNB.",
        "faq_answer",
        "A38:D38",
    ),
    (
        "A40",
        "Q : Certains sites n'ont pas de nom (colonne A vide) ?",
        "faq_question",
        "A40:D40",
    ),
    (
        "A41",
        "R : Un site sans nom n'a pas encore été nommé dans IPPER. Pour lui"
        " attribuer un nom, modifiez la fiche site directement dans la plateforme.",
        "faq_answer",
        "A41:D41",
    ),
    # --- Section: Help ---
    ("A44", "Besoin d'aide ?", "section_band", "A44:D44"),
    ("A45", "Consulter Aides et ressources", "help_link", "A45:D45"),
    ("A46", "Nous contacter: contact@ipper.fr", "help_link", "A46:D46"),
]


def _build_guide_sheet(ws: Worksheet) -> None:
    """Render the read-only "Guide d'utilisation" sheet.

    Layout, dimensions and colors are reproduced verbatim from the spec
    attachment (retravail_export_excel.xlsx, sheet "Guide d'utilisation").
    """
    for coord, text, style, merge_range in GUIDE_CONTENT:
        cell = ws[coord]
        cell.value = text
        _apply_guide_style(cell, style)
        if merge_range:
            ws.merge_cells(merge_range)

    # Attach clickable hyperlinks on the "Besoin d'aide ?" block. The styling
    # (blue color + underline-equivalent visual cue) is already applied via the
    # "help_link" style above; here we only add the URL so the cell becomes a
    # real Excel hyperlink. The mailto: is pre-filled with a subject and body
    # so the user starts from a structured template rather than a blank email.
    ws[GUIDE_FAQ_CELL].hyperlink = GUIDE_FAQ_URL
    ws[GUIDE_CONTACT_CELL].hyperlink = (
        f"mailto:{GUIDE_CONTACT_EMAIL}"
        f"?subject={quote(GUIDE_CONTACT_SUBJECT)}"
        f"&body={quote(GUIDE_CONTACT_BODY)}"
    )

    # Structural empty-row merges preserved from the spec attachment so that
    # the visual rhythm of the sheet (gaps between blocks) matches the source.
    for empty_range in ("A42:D42", "A43:D43", "A47:D47"):
        ws.merge_cells(empty_range)

    _apply_guide_borders(ws)

    # Hide Excel's default cell gridlines so empty rows render as clean white
    # background instead of the gray gridline color.
    ws.sheet_view.showGridLines = False

    # Exact column widths from the spec attachment
    ws.column_dimensions["A"].width = 13.54
    ws.column_dimensions["B"].width = 28.63
    ws.column_dimensions["C"].width = 46.54
    ws.column_dimensions["D"].width = 49.63
    # Hide every column after D so the user only sees the guide area.
    # Combined with sheet protection below this also makes them uneditable.
    ws.column_dimensions.group("E", "XFD", hidden=True)

    ws.protection.sheet = True


def _apply_guide_borders(ws: Worksheet) -> None:
    """Draw the block contours and the column-detail table grid."""
    dark = Side(border_style="thin", color=GUIDE_BORDER_DARK)
    grid = Side(border_style="thin", color=GUIDE_BORDER_GRID)

    # Thin black contour around each block (intro, structure, detail header).
    block_ranges = (
        (GUIDE_INTRO_FIRST_ROW, GUIDE_INTRO_LAST_ROW),
        (GUIDE_STRUCTURE_FIRST_ROW, GUIDE_STRUCTURE_LAST_ROW),
        (GUIDE_DETAIL_HEADER_ROW, GUIDE_DETAIL_HEADER_ROW),
    )
    for first_row, last_row in block_ranges:
        _draw_rectangle_border(
            ws, first_row, last_row, GUIDE_FIRST_COL, GUIDE_LAST_COL, dark
        )

    # Column-detail table: light-gray inner grid, black contour on the
    # outer edges (header top, left column, right column, last row).
    for row in range(GUIDE_DETAIL_TABLE_FIRST_ROW, GUIDE_DETAIL_TABLE_LAST_ROW + 1):
        for col in range(GUIDE_FIRST_COL, GUIDE_LAST_COL + 1):
            top = dark if row == GUIDE_DETAIL_TABLE_FIRST_ROW else grid
            bottom = dark if row == GUIDE_DETAIL_TABLE_LAST_ROW else grid
            left = dark if col == GUIDE_FIRST_COL else grid
            right = dark if col == GUIDE_LAST_COL else grid
            ws.cell(row=row, column=col).border = Border(
                top=top, bottom=bottom, left=left, right=right
            )


def _draw_rectangle_border(
    ws: Worksheet,
    first_row: int,
    last_row: int,
    first_col: int,
    last_col: int,
    side: Side,
) -> None:
    """Draw a single-thickness rectangle border around a cell range."""
    for row in range(first_row, last_row + 1):
        for col in range(first_col, last_col + 1):
            cell = ws.cell(row=row, column=col)
            existing = cell.border
            cell.border = Border(
                top=side if row == first_row else existing.top,
                bottom=side if row == last_row else existing.bottom,
                left=side if col == first_col else existing.left,
                right=side if col == last_col else existing.right,
            )


def _apply_guide_style(cell, style: str | None) -> None:
    """Apply visual styling on a guide cell. ``None`` leaves the default look."""
    if style is None:
        cell.font = Font(name=GUIDE_FONT_NAME, size=10)
        cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        return

    if style == "title":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=14, bold=True, color=HEADER_FONT_COLOR
        )
        cell.fill = PatternFill(
            start_color=GUIDE_TITLE_FILL,
            end_color=GUIDE_TITLE_FILL,
            fill_type="solid",
        )
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "paragraph_centered":
        cell.font = Font(name=GUIDE_FONT_NAME, size=11)
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "section_band":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=12, bold=True, color=HEADER_FONT_COLOR
        )
        cell.fill = PatternFill(
            start_color=GUIDE_SECTION_FILL,
            end_color=GUIDE_SECTION_FILL,
            fill_type="solid",
        )
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "subsection_band":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=11, bold=True, color=GUIDE_SUBSECTION_FONT
        )
        cell.fill = PatternFill(
            start_color=GUIDE_SUBSECTION_FILL,
            end_color=GUIDE_SUBSECTION_FILL,
            fill_type="solid",
        )
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    elif style == "paragraph_italic":
        cell.font = Font(name=GUIDE_FONT_NAME, size=10, italic=True)
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    elif style == "table_header":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=HEADER_FONT_COLOR
        )
        cell.fill = PatternFill(
            start_color=GUIDE_TABLE_HEADER_FILL,
            end_color=GUIDE_TABLE_HEADER_FILL,
            fill_type="solid",
        )
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "col_site_letter":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=GUIDE_COL_SITE_FONT
        )
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "col_site_name":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=GUIDE_COL_SITE_FONT
        )
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    elif style == "col_batiment_letter":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=GUIDE_COL_BATIMENT_FONT
        )
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    elif style == "col_batiment_name":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=GUIDE_COL_BATIMENT_FONT
        )
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    elif style == "faq_question":
        cell.font = Font(
            name=GUIDE_FONT_NAME, size=10, bold=True, color=GUIDE_SUBSECTION_FONT
        )
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    elif style == "faq_answer":
        cell.font = Font(name=GUIDE_FONT_NAME, size=10)
        cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    elif style == "help_link":
        cell.font = Font(name=GUIDE_FONT_NAME, size=11, color=GUIDE_HYPERLINK_FONT)
        cell.alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)
