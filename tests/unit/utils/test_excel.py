"""Tests for the Excel helpers used by the v2 export (IS-948)."""

from datetime import datetime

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
from app.utils.excel import export_to_excel, make_excel_filename


DATA_SHEET_TITLE = "Sites et bâtiments"


class TestMakeExcelFilename:
    """make_excel_filename produces an export_sites_{slug}_{DD-MM-YYYY}.xlsx name."""

    def test_uses_export_sites_prefix_and_date_format(self):
        """
        GIVEN an OP name
        WHEN  make_excel_filename runs
        THEN  the result starts with 'export_sites_' and ends with the current
              date in DD-MM-YYYY format
        """
        name = make_excel_filename("Mairie de Vincennes")
        today = datetime.now().strftime("%d-%m-%Y")
        assert name.startswith("export_sites_")
        assert name.endswith(f"_{today}.xlsx")

    def test_slug_is_lowercase_and_hyphen_separated(self):
        """
        GIVEN an OP name with mixed case and spaces
        WHEN  make_excel_filename runs
        THEN  the slug is lowercase with hyphens separating words
        """
        name = make_excel_filename("Mairie de Vincennes")
        assert "mairie-de-vincennes" in name
        assert "Mairie" not in name

    def test_special_characters_are_collapsed_into_single_hyphen(self):
        """
        GIVEN an OP name with punctuation
        WHEN  make_excel_filename runs
        THEN  consecutive non-alphanumeric chars become a single '-'
        """
        name = make_excel_filename("Commune de Vincennes!!!")
        assert "commune-de-vincennes" in name
        assert "---" not in name

    def test_diacritics_are_stripped_via_nfkd(self):
        """
        GIVEN an OP name containing diacritics
        WHEN  make_excel_filename runs
        THEN  accented letters are normalized to their ASCII base so e.g.
              "Saint-Étienne" yields "saint-etienne" (not "saint-tienne")
        """
        name = make_excel_filename("Saint-Étienne")
        assert "saint-etienne" in name

    @pytest.mark.parametrize(
        "op_name,expected_slug",
        [
            ("École", "ecole"),
            ("OP avec ç et é", "op-avec-c-et-e"),
            ("Cœur de Ville", "coeur-de-ville"),
            ("Œuvre", "oeuvre"),
            ("cæsar", "caesar"),
        ],
    )
    def test_diacritics_and_ligatures_normalize_to_ascii(
        self, op_name: str, expected_slug: str
    ):
        """
        GIVEN an OP name with accented letters or French ligatures (œ, æ)
        WHEN  make_excel_filename runs
        THEN  the slug uses the ASCII equivalent so the file name stays
              portable across filesystems and shells
        """
        name = make_excel_filename(op_name)
        assert f"_{expected_slug}_" in name

    def test_none_op_name_falls_back_to_organisme(self):
        """
        GIVEN op_name is None
        WHEN  make_excel_filename runs
        THEN  the slug defaults to 'organisme'
        """
        name = make_excel_filename(None)
        assert "organisme" in name

    def test_empty_op_name_falls_back_to_organisme(self):
        """
        GIVEN op_name is an empty string or whitespace
        WHEN  make_excel_filename runs
        THEN  the slug defaults to 'organisme'
        """
        assert "organisme" in make_excel_filename("")
        assert "organisme" in make_excel_filename("   ")

    @pytest.mark.parametrize(
        "op_name,expected_slug",
        [
            ("OP 1", "op-1"),
            ("ACME", "acme"),
            ("a/b/c", "a-b-c"),
        ],
    )
    def test_parametrized_slug_examples(self, op_name, expected_slug):
        """
        GIVEN various OP names
        WHEN  make_excel_filename runs
        THEN  the slug matches the expected normalized form
        """
        name = make_excel_filename(op_name)
        assert f"_{expected_slug}_" in name


def _row(site_uuid: str, batiment_name: str, **overrides) -> dict:
    base = {
        INTERNAL_SITE_UUID: site_uuid,
        INTERNAL_HAS_MISSING_SURFACES: False,
        HEADER_NOM_SITE: f"Site {site_uuid}",
        HEADER_COMMUNE: "Vincennes 94300",
        HEADER_ADRESSE_SITE: "74 Rue de Fontenay",
        HEADER_PARCELLES: "920400000AB0123",
        HEADER_USAGE_SITE: "administratif",
        HEADER_SURFACE_SITE: 1500.0,
        HEADER_NOM_BATIMENT: batiment_name,
        HEADER_ADRESSE_BATIMENT: "74 Rue de Fontenay, 94300 Vincennes",
        HEADER_ANNEE_CONSTRUCTION: 1980,
        HEADER_SURFACE_BATIMENT: 500.0,
        HEADER_RNBS: "RNB-001",
        HEADER_USAGE_BATIMENT: "administratif",
        HEADER_OCCUPANT_PRINCIPAL: "Mairie",
        HEADER_PROPRIETAIRE: "552081317",
    }
    base.update(overrides)
    return base


class TestGuideSheetHelpLinks:
    """The "Besoin d'aide ?" block of the guide sheet must expose
    clickable hyperlinks (FAQ URL + mailto contact), not plain text."""

    def test_faq_cell_links_to_public_faq_url(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  guide cell A45 ("Consulter l'Aides et ressources") is a real
              hyperlink pointing to the public IPPER FAQ on GitBook
        """
        buffer = export_to_excel([_row("A", "Bât A1")])
        wb = load_workbook(buffer)
        ws = wb["Guide d'utilisation"]
        link = ws["A45"].hyperlink
        assert link is not None, "A45 must carry an Excel hyperlink"
        assert link.target == "https://actee-fnccr.gitbook.io/ipper-faq"

    def test_contact_cell_links_to_mailto_with_prefilled_subject_and_body(self):
        """
        GIVEN any export
        WHEN  export_to_excel runs
        THEN  guide cell A46 ("Nous contacter…") is a real mailto: hyperlink
              targeting contact@ipper.fr with a prefilled subject and body so
              the user lands on a structured email template
        """
        buffer = export_to_excel([_row("A", "Bât A1")])
        wb = load_workbook(buffer)
        ws = wb["Guide d'utilisation"]
        link = ws["A46"].hyperlink
        assert link is not None, "A46 must carry an Excel hyperlink"
        assert link.target.startswith("mailto:contact@ipper.fr?")
        assert "subject=" in link.target
        assert "body=" in link.target
        # Body is URL-encoded; check a recognizable French-encoded fragment
        # ("Bonjour" survives quoting unchanged) instead of asserting the full
        # encoded payload, which is brittle.
        assert "Bonjour" in link.target


class TestExportToExcelNoVerticalMerge:
    """The data sheet must never vertically merge site columns: Excel native
    sort, filter, and pivot tables only work when each batiment row carries
    its own site values."""

    def test_no_merged_cells_in_data_sheet_with_multi_batiment_sites(self):
        """
        GIVEN two sites with multiple batiments each
        WHEN  export_to_excel runs
        THEN  the data sheet has no merged cell ranges at all
              (regression guard against re-introducing the v2 vertical merge)
        """
        rows = [
            _row("A", "Bât A1"),
            _row("A", "Bât A2"),
            _row("A", "Bât A3"),
            _row("B", "Bât B1"),
            _row("B", "Bât B2"),
        ]
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb[DATA_SHEET_TITLE]
        assert list(ws.merged_cells.ranges) == []

    def test_site_values_are_repeated_on_every_batiment_row(self):
        """
        GIVEN a site with three batiments
        WHEN  export_to_excel runs
        THEN  every batiment row carries the site value in all 6 site
              columns (A→F), so Excel sort/filter/pivot work natively
        """
        rows = [
            _row("A", "Bât A1", **{HEADER_NOM_SITE: "Site Alpha"}),
            _row("A", "Bât A2", **{HEADER_NOM_SITE: "Site Alpha"}),
            _row("A", "Bât A3", **{HEADER_NOM_SITE: "Site Alpha"}),
        ]
        buffer = export_to_excel(rows)
        wb = load_workbook(buffer)
        ws = wb[DATA_SHEET_TITLE]
        last_site_col = EXPORT_HEADERS.index(HEADER_SURFACE_SITE) + 1
        for data_row in range(2, 5):
            for col in range(1, last_site_col + 1):
                assert ws.cell(data_row, col).value is not None, (
                    f"site col {col} on row {data_row} should carry the "
                    "repeated site value, not be empty"
                )
