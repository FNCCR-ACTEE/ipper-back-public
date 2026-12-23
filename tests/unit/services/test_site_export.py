"""Tests for the v2 site export (IS-948)."""

from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4

from openpyxl import load_workbook
import pytest

from app.constants.site_export import (
    EXPORT_HEADERS,
    HEADER_ADRESSE_BATIMENT,
    HEADER_ADRESSE_SITE,
    HEADER_ANNEE_CONSTRUCTION,
    HEADER_COMMUNE,
    HEADER_NOM_BATIMENT,
    HEADER_NOM_SITE,
    HEADER_OCCUPANT_PRINCIPAL,
    HEADER_PARCELLES,
    HEADER_PROPRIETAIRE,
    HEADER_RNBS,
    HEADER_SURFACE_BATIMENT,
    HEADER_SURFACE_SITE,
    HEADER_USAGE_BATIMENT,
    HEADER_USAGE_SITE,
    INTERNAL_HAS_MISSING_SURFACES,
    INTERNAL_SITE_UUID,
)
from app.enums.usage_batiment import UsageBatimentEnum
from app.models.batiment import Batiment
from app.models.site import Site
from app.schemas.adresse import AdresseResponse
from app.services.site_export import build_export_rows
from app.utils.excel import compute_site_ranges, export_to_excel


@pytest.fixture
def mock_adresse():
    return AdresseResponse(
        cle_interop_ban="94033_6216_00009",
        numero=13,
        rep="bis",
        nom_voie="rue Marcel Cachan",
        code_postal="94230",
        nom_commune="Cachan",
        code_insee="94033",
        x=2.33,
        y=48.79,
    )


@pytest.fixture
def mock_batiment_rnb():
    rnb = Mock()
    rnb.rnb_id = "RNB-TEST-001"
    return rnb


@pytest.fixture
def mock_parcelle():
    parcelle = Mock()
    parcelle.reference_cadastrale = "920400000AB0123"
    return parcelle


@pytest.fixture
def mock_batiment(mock_adresse, mock_batiment_rnb):
    batiment = Mock(spec=Batiment)
    batiment.nom = "Bâtiment A"
    batiment.adresse_principale = mock_adresse
    batiment.adresse_manuelle = None
    batiment.annee_construction = 1980
    batiment.siren_proprietaire = "552081317"
    batiment.siren_occupant = "443061841"
    batiment.usage_principal = UsageBatimentEnum.administratif
    batiment.surface_plancher = 150.5
    batiment.batiment_rnbs = [mock_batiment_rnb]
    return batiment


@pytest.fixture
def mock_site(mock_adresse, mock_batiment, mock_parcelle):
    site = Mock(spec=Site)
    site.id = uuid4()
    site.nom = "Site Test"
    site.adresse_principale = mock_adresse
    site.adresse_manuelle = None
    site.usage_principal = UsageBatimentEnum.administratif
    site.surface_totale = 150.5
    site.surfaces_manquantes = 0
    site.batiments = [mock_batiment]
    site.site_parcelles = [mock_parcelle]
    return site


class TestBuildExportRows:
    """build_export_rows produces one row per batiment with site columns
    repeated, exposing internal grouping markers for the Excel writer."""

    def test_single_site_single_batiment_maps_every_column(self, mock_site):
        """
        GIVEN a site with one batiment, one RNB, one parcelle
        WHEN  build_export_rows runs
        THEN  every v2 column is populated from the expected source
        """
        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert len(rows) == 1
        row = rows[0]
        assert row[HEADER_NOM_SITE] == "Site Test"
        assert row[HEADER_COMMUNE] == "Cachan 94230"
        assert row[HEADER_ADRESSE_SITE] == "13 bis rue Marcel Cachan"
        assert row[HEADER_PARCELLES] == "920400000AB0123"
        assert row[HEADER_USAGE_SITE] == "Administratif et bureaux"
        assert row[HEADER_SURFACE_SITE] == 150.5
        assert row[HEADER_NOM_BATIMENT] == "Bâtiment A"
        assert row[HEADER_ADRESSE_BATIMENT] == "13 bis rue Marcel Cachan, 94230 Cachan"
        assert row[HEADER_ANNEE_CONSTRUCTION] == 1980
        assert row[HEADER_SURFACE_BATIMENT] == 150.5
        assert row[HEADER_RNBS] == "RNB-TEST-001"
        assert row[HEADER_USAGE_BATIMENT] == "Administratif et bureaux"
        assert row[HEADER_OCCUPANT_PRINCIPAL] == "443061841"
        assert row[HEADER_PROPRIETAIRE] == "552081317"

    def test_multiple_rnbs_are_newline_joined_and_sorted(
        self, mock_site, mock_batiment, mock_batiment_rnb
    ):
        """
        GIVEN a batiment with two RNBs in arbitrary order
        WHEN  build_export_rows runs
        THEN  col K = sorted RNBs joined by '\\n'
        """
        # GIVEN
        rnb2 = Mock()
        rnb2.rnb_id = "RNB-AAA-000"
        mock_batiment.batiment_rnbs = [mock_batiment_rnb, rnb2]

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_RNBS] == "RNB-AAA-000\nRNB-TEST-001"

    def test_multiple_parcelles_are_newline_joined_and_sorted(
        self, mock_site, mock_parcelle
    ):
        """
        GIVEN a site with three parcelles
        WHEN  build_export_rows runs
        THEN  col D = sorted parcelle references joined by '\\n'
        """
        # GIVEN
        p2 = Mock()
        p2.reference_cadastrale = "920400000AB0001"
        p3 = Mock()
        p3.reference_cadastrale = "920400000AB0500"
        mock_site.site_parcelles = [mock_parcelle, p2, p3]

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_PARCELLES] == (
            "920400000AB0001\n920400000AB0123\n920400000AB0500"
        )

    def test_site_without_parcelles_yields_empty_cell(self, mock_site):
        """
        GIVEN a site with no parcelle
        WHEN  build_export_rows runs
        THEN  col D is None (renders as empty cell)
        """
        # GIVEN
        mock_site.site_parcelles = []

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_PARCELLES] is None

    def test_site_without_batiment_emits_one_empty_batiment_row(
        self, mock_adresse, mock_parcelle
    ):
        """
        GIVEN a site without any batiment (IS-829)
        WHEN  build_export_rows runs
        THEN  one row exists with site block populated and batiment block empty
        """
        # GIVEN
        site = Mock(spec=Site)
        site.id = uuid4()
        site.nom = "Site Sans Bâtiment"
        site.adresse_principale = mock_adresse
        site.adresse_manuelle = None
        site.usage_principal = UsageBatimentEnum.administratif
        site.surface_totale = None
        site.surfaces_manquantes = 0
        site.batiments = []
        site.site_parcelles = [mock_parcelle]

        # WHEN
        rows = build_export_rows([site])

        # THEN
        assert len(rows) == 1
        row = rows[0]
        assert row[HEADER_NOM_SITE] == "Site Sans Bâtiment"
        assert row[HEADER_PARCELLES] == "920400000AB0123"
        assert row[HEADER_NOM_BATIMENT] == ""
        assert row[HEADER_ADRESSE_BATIMENT] is None
        assert row[HEADER_ANNEE_CONSTRUCTION] is None
        assert row[HEADER_SURFACE_BATIMENT] is None
        assert row[HEADER_RNBS] is None
        assert row[HEADER_USAGE_BATIMENT] is None
        assert row[HEADER_OCCUPANT_PRINCIPAL] is None
        assert row[HEADER_PROPRIETAIRE] is None

    def test_surface_totale_none_yields_none(self, mock_site):
        """
        GIVEN Site.surface_totale = None
        WHEN  build_export_rows runs
        THEN  col F = None (empty cell in Excel)
        """
        # GIVEN
        mock_site.surface_totale = None

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_SURFACE_SITE] is None

    def test_surface_totale_passes_through_numeric(self, mock_site):
        """
        GIVEN Site.surface_totale = 1500.0
        WHEN  build_export_rows runs
        THEN  col F = 1500.0 verbatim (no Excel formula injected)
        """
        # GIVEN
        mock_site.surface_totale = 1500.0

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_SURFACE_SITE] == 1500.0

    def test_owner_and_occupant_columns_use_siren(self, mock_site, mock_batiment):
        """
        GIVEN a batiment with siren_proprietaire and siren_occupant
        WHEN  build_export_rows runs
        THEN  the owner column = siren_proprietaire and the occupant column =
              siren_occupant
        """
        # GIVEN
        mock_batiment.siren_proprietaire = "552081317"
        mock_batiment.siren_occupant = "443061841"

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_PROPRIETAIRE] == "552081317"
        assert rows[0][HEADER_OCCUPANT_PRINCIPAL] == "443061841"

    def test_proprietaire_none_yields_empty_cell(self, mock_site, mock_batiment):
        """
        GIVEN siren_proprietaire = None
        WHEN  build_export_rows runs
        THEN  col N = None
        """
        # GIVEN
        mock_batiment.siren_proprietaire = None

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_PROPRIETAIRE] is None

    def test_surface_manquante_flag_is_set_when_surfaces_manquantes_positive(
        self, mock_site
    ):
        """
        GIVEN Site.surfaces_manquantes > 0
        WHEN  build_export_rows runs
        THEN  the internal flag is True so the Excel writer can add a comment
        """
        # GIVEN
        mock_site.surfaces_manquantes = 2

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][INTERNAL_HAS_MISSING_SURFACES] is True

    def test_surface_manquante_flag_false_when_none_or_zero(self, mock_site):
        """
        GIVEN Site.surfaces_manquantes in {None, 0}
        WHEN  build_export_rows runs
        THEN  the internal flag is False
        """
        # GIVEN/WHEN/THEN
        mock_site.surfaces_manquantes = 0
        assert build_export_rows([mock_site])[0][INTERNAL_HAS_MISSING_SURFACES] is False
        mock_site.surfaces_manquantes = None
        assert build_export_rows([mock_site])[0][INTERNAL_HAS_MISSING_SURFACES] is False

    def test_site_name_is_passed_through_without_normalization(self, mock_site):
        """
        GIVEN Site.nom is the lowercase literal 'site'
        WHEN  build_export_rows runs
        THEN  col A is the raw value (no 'Site non indiqué' fallback)
        """
        # GIVEN
        mock_site.nom = "site"

        # WHEN
        rows = build_export_rows([mock_site])

        # THEN
        assert rows[0][HEADER_NOM_SITE] == "site"


class TestComputeSiteRanges:
    """compute_site_ranges groups consecutive rows by site UUID."""

    def _row(self, site_uuid: str, missing: bool = False) -> dict:
        return {
            INTERNAL_SITE_UUID: site_uuid,
            INTERNAL_HAS_MISSING_SURFACES: missing,
        }

    def test_returns_empty_list_when_no_rows(self):
        """
        GIVEN no rows
        WHEN  compute_site_ranges runs
        THEN  returns []
        """
        assert compute_site_ranges([]) == []

    def test_single_site_single_row(self):
        """
        GIVEN one row for one site
        WHEN  compute_site_ranges runs
        THEN  one range covering worksheet row 2 only
        """
        rows = [self._row("A")]
        ranges = compute_site_ranges(rows)
        assert len(ranges) == 1
        assert ranges[0].first_row == 2
        assert ranges[0].last_row == 2

    def test_single_site_multiple_rows(self):
        """
        GIVEN three rows for one site
        WHEN  compute_site_ranges runs
        THEN  one range covering rows 2→4
        """
        rows = [self._row("A"), self._row("A"), self._row("A")]
        ranges = compute_site_ranges(rows)
        assert len(ranges) == 1
        assert ranges[0].first_row == 2
        assert ranges[0].last_row == 4

    def test_two_consecutive_sites(self):
        """
        GIVEN site A with 2 rows then site B with 3 rows
        WHEN  compute_site_ranges runs
        THEN  two ranges 2→3 and 4→6
        """
        rows = [
            self._row("A"),
            self._row("A"),
            self._row("B"),
            self._row("B"),
            self._row("B"),
        ]
        ranges = compute_site_ranges(rows)
        assert len(ranges) == 2
        assert (ranges[0].first_row, ranges[0].last_row) == (2, 3)
        assert (ranges[1].first_row, ranges[1].last_row) == (4, 6)

    def test_missing_surface_flag_is_preserved_per_site(self):
        """
        GIVEN site A with missing surface flag, site B without
        WHEN  compute_site_ranges runs
        THEN  each range carries its own flag
        """
        rows = [
            self._row("A", missing=True),
            self._row("A", missing=True),
            self._row("B", missing=False),
        ]
        ranges = compute_site_ranges(rows)
        assert ranges[0].has_missing_surfaces is True
        assert ranges[1].has_missing_surfaces is False


class TestExportToExcel:
    """export_to_excel renders the workbook expected by the v2 spec."""

    def _make_row(self, **overrides) -> dict:
        base = {
            INTERNAL_SITE_UUID: "site-uuid",
            INTERNAL_HAS_MISSING_SURFACES: False,
            HEADER_NOM_SITE: "Site A",
            HEADER_COMMUNE: "Vincennes 94300",
            HEADER_ADRESSE_SITE: "74 Rue de Fontenay",
            HEADER_PARCELLES: "920400000AB0123",
            HEADER_USAGE_SITE: "Administratif et bureaux",
            HEADER_SURFACE_SITE: 1500.0,
            HEADER_NOM_BATIMENT: "Bât A",
            HEADER_ADRESSE_BATIMENT: "74 Rue de Fontenay, 94300 Vincennes",
            HEADER_ANNEE_CONSTRUCTION: 1980,
            HEADER_SURFACE_BATIMENT: 1500.0,
            HEADER_RNBS: "RNB-001",
            HEADER_USAGE_BATIMENT: "Administratif et bureaux",
            HEADER_OCCUPANT_PRINCIPAL: "Mairie",
            HEADER_PROPRIETAIRE: "552081317",
        }
        base.update(overrides)
        return base

    def test_workbook_has_two_sheets(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  workbook has both 'Sites et bâtiments' and 'Guide d'utilisation'
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        assert "Sites et bâtiments" in wb.sheetnames
        assert "Guide d'utilisation" in wb.sheetnames

    def test_guide_sheet_is_first(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  "Guide d'utilisation" is the first (and active) sheet so users
              see the guide first when they open the file
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        assert wb.sheetnames[0] == "Guide d'utilisation"
        assert wb.sheetnames[1] == "Sites et bâtiments"

    def test_headers_match_v2_spec_in_order(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  data sheet row 1 lists the 14 v2 headers in order
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        actual_headers = [ws.cell(1, col).value for col in range(1, 15)]
        assert actual_headers == EXPORT_HEADERS

    def test_data_sheet_does_not_expose_site_id_column(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  'Site ID' is absent from headers (no leftover hidden column)
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
        assert "Site ID" not in headers

    def test_first_data_row_is_frozen(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  ws.freeze_panes == 'A2' (header always visible while scrolling)
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        assert ws.freeze_panes == "A2"

    def test_site_blocks_alternate_colored_and_neutral(self):
        """
        GIVEN three sites
        WHEN  export_to_excel runs
        THEN  even-indexed sites use the colored palette (light blue on the
              site block, light green on the batiment block) and odd-indexed
              sites use the neutral white palette
        """
        rows = [
            self._make_row(__site_uuid__="A", **{HEADER_NOM_SITE: "Site A"}),
            self._make_row(__site_uuid__="B", **{HEADER_NOM_SITE: "Site B"}),
            self._make_row(__site_uuid__="C", **{HEADER_NOM_SITE: "Site C"}),
        ]
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        # Site A (idx 0, colored) on row 2: blue on col A (site), green on col G (batiment)
        assert ws.cell(2, 1).fill.start_color.rgb == "00DBE5F1"
        assert ws.cell(2, 7).fill.start_color.rgb == "00EBF1DD"
        # Site B (idx 1, neutral) on row 3: white everywhere
        assert ws.cell(3, 1).fill.start_color.rgb == "00FFFFFF"
        assert ws.cell(3, 7).fill.start_color.rgb == "00FFFFFF"
        # Site C (idx 2, colored again) on row 4
        assert ws.cell(4, 1).fill.start_color.rgb == "00DBE5F1"
        assert ws.cell(4, 7).fill.start_color.rgb == "00EBF1DD"

    def test_header_row_uses_dark_blue_for_site_and_dark_green_for_batiment(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  header cols A→F are filled in dark blue (#3B608D) and cols
              G→N in dark green (#748C42), matching the PJ maquette
        """
        rows = [self._make_row()]
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        # cols 1→6 = site block, dark blue
        for col in range(1, 7):
            assert ws.cell(1, col).fill.start_color.rgb == "003B608D"
        # cols 7→14 = batiment block, dark green
        for col in range(7, 15):
            assert ws.cell(1, col).fill.start_color.rgb == "00748C42"

    def test_surface_manquante_comment_present_when_flagged(self):
        """
        GIVEN a site with missing surfaces flagged
        WHEN  export_to_excel runs
        THEN  the 'Surface totale site' cell carries a non-empty comment
        """
        row = self._make_row(**{INTERNAL_HAS_MISSING_SURFACES: True})
        buffer = export_to_excel([row])
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        surface_col = EXPORT_HEADERS.index(HEADER_SURFACE_SITE) + 1
        comment = ws.cell(2, surface_col).comment
        assert comment is not None
        assert "Surface" in comment.text

    def test_no_comment_when_site_has_no_missing_surfaces(self):
        """
        GIVEN surfaces_manquantes flag is False
        WHEN  export_to_excel runs
        THEN  the surface cell has no comment
        """
        row = self._make_row(**{INTERNAL_HAS_MISSING_SURFACES: False})
        buffer = export_to_excel([row])
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]
        surface_col = EXPORT_HEADERS.index(HEADER_SURFACE_SITE) + 1
        assert ws.cell(2, surface_col).comment is None

    def test_guide_sheet_is_protected(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  the guide sheet is marked as read-only
        """
        buffer = export_to_excel([self._make_row()])
        wb = load_workbook(buffer)
        guide = wb["Guide d'utilisation"]
        assert guide.protection.sheet is True
        assert guide["A1"].value.startswith("GUIDE D'UTILISATION")

    def test_returns_bytesio(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  the result is a BytesIO ready to stream
        """
        buffer = export_to_excel([self._make_row()])
        assert isinstance(buffer, BytesIO)


class TestExportCsvInjectionDefense:
    """Defense-in-depth: malicious values that bypass the input layer must
    still be neutralized by the export writer."""

    def _make_row(self, **overrides) -> dict:
        base = {
            INTERNAL_SITE_UUID: "site-uuid",
            INTERNAL_HAS_MISSING_SURFACES: False,
            HEADER_NOM_SITE: "Site A",
            HEADER_COMMUNE: "Test 75001",
            HEADER_ADRESSE_SITE: "Test",
            HEADER_PARCELLES: None,
            HEADER_USAGE_SITE: "TEST",
            HEADER_SURFACE_SITE: 100,
            HEADER_NOM_BATIMENT: "Bât A",
            HEADER_ADRESSE_BATIMENT: "Test",
            HEADER_ANNEE_CONSTRUCTION: 1980,
            HEADER_SURFACE_BATIMENT: 100,
            HEADER_RNBS: "RNB-001",
            HEADER_USAGE_BATIMENT: "TEST",
            HEADER_OCCUPANT_PRINCIPAL: "Test",
            HEADER_PROPRIETAIRE: "552081317",
        }
        base.update(overrides)
        return base

    def test_export_neutralizes_hyperlink_formula_in_occupant_principal(self):
        """
        GIVEN a row whose 'Occupant principal' would parse as HYPERLINK
        WHEN  exporting to Excel
        THEN  the cell is rendered as text prefixed with a single quote
        """
        # GIVEN
        payload = '=HYPERLINK("file:///etc/hosts","Ouvrir fichier")'
        rows = [self._make_row(**{HEADER_OCCUPANT_PRINCIPAL: payload})]

        # WHEN
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]

        # THEN
        occupant_col = EXPORT_HEADERS.index(HEADER_OCCUPANT_PRINCIPAL) + 1
        cell = ws.cell(2, occupant_col)
        assert cell.data_type == "s"
        assert isinstance(cell.value, str)
        assert cell.value == "'" + payload

    @pytest.mark.parametrize("leading_char", ["=", "+", "-", "@", "\t"])
    def test_export_prefixes_all_documented_formula_trigger_characters(
        self, leading_char
    ):
        """
        GIVEN any documented formula trigger as the first character
        WHEN  exporting to Excel
        THEN  the cell is text-typed and prefixed with a single quote
        """
        # GIVEN
        payload = f"{leading_char}attack"
        rows = [self._make_row(**{HEADER_PROPRIETAIRE: payload})]

        # WHEN
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]

        # THEN
        proprio_col = EXPORT_HEADERS.index(HEADER_PROPRIETAIRE) + 1
        cell = ws.cell(2, proprio_col)
        assert cell.data_type == "s"
        assert cell.value == "'" + payload

    @pytest.mark.parametrize("leading_char", ["\r", "\n"])
    def test_export_prefixes_leading_newline_payloads(self, leading_char):
        """
        GIVEN a value starting with CR or LF
        WHEN  exporting to Excel
        THEN  the cell is text-typed and prefixed with a single quote
        """
        # GIVEN
        payload = f"{leading_char}attack"
        rows = [self._make_row(**{HEADER_PROPRIETAIRE: payload})]

        # WHEN
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]

        # THEN
        proprio_col = EXPORT_HEADERS.index(HEADER_PROPRIETAIRE) + 1
        cell = ws.cell(2, proprio_col)
        assert cell.data_type == "s"
        assert isinstance(cell.value, str)
        assert cell.value.startswith("'")
        assert "attack" in cell.value

    def test_export_preserves_numeric_dtypes(self):
        """
        GIVEN a row with numeric values (year, surface)
        WHEN  exporting to Excel
        THEN  numeric cells keep their numeric dtype
        """
        # GIVEN
        rows = [self._make_row()]

        # WHEN
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]

        # THEN
        annee_col = EXPORT_HEADERS.index(HEADER_ANNEE_CONSTRUCTION) + 1
        surface_col = EXPORT_HEADERS.index(HEADER_SURFACE_BATIMENT) + 1
        assert ws.cell(2, annee_col).value == 1980
        assert ws.cell(2, surface_col).value == 100

    def test_export_leaves_safe_strings_unchanged(self):
        """
        GIVEN cells containing legitimate text without leading trigger
        WHEN  exporting to Excel
        THEN  values are written as-is (no spurious apostrophe)
        """
        # GIVEN
        rows = [self._make_row(**{HEADER_OCCUPANT_PRINCIPAL: "Mairie de Malakoff"})]

        # WHEN
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb["Sites et bâtiments"]

        # THEN
        occupant_col = EXPORT_HEADERS.index(HEADER_OCCUPANT_PRINCIPAL) + 1
        assert ws.cell(2, occupant_col).value == "Mairie de Malakoff"
