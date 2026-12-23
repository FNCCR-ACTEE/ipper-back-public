"""Unit tests for the site import service.

Focus on pure functions: parsing, validation, merging,
boolean/number parsing, etc.
"""

import io

from fastapi import UploadFile
import pytest

from app.exceptions.site_import import SiteImportValidationError
from app.models.batiment import BatimentRNB
from app.services import site_import as site_import_module
from app.services.site_import import (
    RNB_ID_MAX_LENGTH,
    _clean_pdl_identifier,
    _collect_pdl_data,
    _first_non_empty,
    _normalize_usage_label,
    _parse_bool,
    _parse_date,
    _parse_float,
    _parse_int,
    _parse_usage_from_typologie,
    _partition_parcelle_refs,
    _remove_emojis,
    _split_semicolon_values,
    _validate_pdl_identifier,
    _validate_usage_principal,
    import_sites_from_csv,
    merge_batiment_rows,
    parse_csv,
    read_import_upload,
    validate_columns,
    validate_import_file_size_or_raise,
)


class TestParseBool:
    """Tests for _parse_bool helper."""

    def test_true(self):
        assert _parse_bool("TRUE") is True

    def test_false(self):
        assert _parse_bool("FALSE") is False

    def test_case_insensitive(self):
        assert _parse_bool("true") is True
        assert _parse_bool("True") is True

    def test_empty_string(self):
        assert _parse_bool("") is None

    def test_none(self):
        assert _parse_bool(None) is None

    def test_whitespace_only(self):
        assert _parse_bool("   ") is None

    @pytest.mark.parametrize(
        "raw",
        [
            "1",
            "1.0",
            "1,0",
            "OUI",
            "Oui",
            "YES",
            "yes",
            "VRAI",
            "vrai",
            "Y",
            "y",
            "T",
            "t",
            "✅ Oui",
            "✔ oui",
            "  oui  ",
        ],
    )
    def test_true_synonyms(self, raw: str):
        assert _parse_bool(raw) is True

    @pytest.mark.parametrize(
        "raw",
        [
            "0",
            "0.0",
            "0,0",
            "NON",
            "Non",
            "NO",
            "no",
            "FAUX",
            "faux",
            "N",
            "n",
            "F",
            "f",
            "❌ Non",
            "✗ non",
            "  non  ",
        ],
    )
    def test_false_synonyms(self, raw: str):
        assert _parse_bool(raw) is False

    def test_bool_input_passthrough(self):
        assert _parse_bool(True) is True
        assert _parse_bool(False) is False

    def test_int_input(self):
        assert _parse_bool(1) is True
        assert _parse_bool(0) is False

    @pytest.mark.parametrize("raw", ["2", "1.5", "peut-être", "unknown", "✅", "❌"])
    def test_unknown_value_returns_none(self, raw: str):
        assert _parse_bool(raw) is None


class TestParseFloat:
    """Tests for _parse_float helper."""

    def test_valid_float(self):
        assert _parse_float("123.45") == 123.45

    def test_zero_returns_none(self):
        """Business rule: 0 → NULL."""
        assert _parse_float("0") is None
        assert _parse_float("0.0") is None

    def test_empty_string(self):
        assert _parse_float("") is None

    def test_none(self):
        assert _parse_float(None) is None

    def test_invalid(self):
        assert _parse_float("abc") is None

    def test_negative(self):
        assert _parse_float("-1.5") == -1.5

    def test_rounds_to_two_decimals(self):
        """Business rule: max 2 decimal places stored."""
        assert _parse_float("1200.567") == 1200.57

    def test_rounds_down_to_two_decimals(self):
        assert _parse_float("1200.564") == 1200.56

    def test_two_decimals_unchanged(self):
        assert _parse_float("1200.56") == 1200.56

    def test_tiny_value_rounds_to_zero_returns_none(self):
        """Value rounding to 0.00 is treated as not filled in (NULL)."""
        assert _parse_float("0.004") is None


class TestParseInt:
    """Tests for _parse_int helper."""

    def test_valid_int(self):
        assert _parse_int("1980") == 1980

    def test_float_string(self):
        assert _parse_int("1980.0") == 1980

    def test_empty_string(self):
        assert _parse_int("") is None

    def test_none(self):
        assert _parse_int(None) is None

    def test_invalid(self):
        assert _parse_int("abc") is None


class TestParseDate:
    """Tests for _parse_date helper."""

    def test_valid_date(self):
        from datetime import date

        assert _parse_date("2024-01-15") == date(2024, 1, 15)

    def test_empty_string(self):
        assert _parse_date("") is None

    def test_none(self):
        assert _parse_date(None) is None

    def test_invalid_date(self):
        assert _parse_date("not-a-date") is None

    def test_whitespace_only(self):
        assert _parse_date("   ") is None


class TestFirstNonEmpty:
    """Tests for _first_non_empty helper."""

    def test_returns_first_non_empty(self):
        assert _first_non_empty([None, "", "hello", "world"]) == "hello"

    def test_all_empty_returns_none(self):
        assert _first_non_empty([None, "", None]) is None

    def test_empty_list(self):
        assert _first_non_empty([]) is None

    def test_all_non_empty(self):
        assert _first_non_empty(["a", "b", "c"]) == "a"


class TestValidateUsagePrincipal:
    """Tests for _validate_usage_principal helper."""

    def test_valid_enum_value(self):
        assert _validate_usage_principal("ecole") == "ecole"
        assert _validate_usage_principal("mairie") == "mairie"
        assert _validate_usage_principal("lycee") == "lycee"
        assert _validate_usage_principal("administratif") == "administratif"

    def test_none_returns_none(self):
        assert _validate_usage_principal(None) is None

    def test_empty_string_returns_none(self):
        assert _validate_usage_principal("") is None

    def test_whitespace_only_returns_none(self):
        assert _validate_usage_principal("   ") is None

    def test_invalid_value_returns_none(self):
        assert _validate_usage_principal("INVALID_USAGE") is None

    def test_french_typo_label_returns_none(self):
        """Typologie labels like 'Écoles' are not valid enum values."""
        assert _validate_usage_principal("Écoles") is None

    def test_context_appended_to_warning(self, caplog):
        """Context is included in the warning message."""
        import logging

        caplog.set_level(logging.WARNING)
        result = _validate_usage_principal("INVALID", context="bâtiment Test")
        assert result is None
        assert "bâtiment Test" in caplog.text
        assert "INVALID" in caplog.text


class TestParseCSV:
    """Tests for parse_csv function."""

    def test_valid_csv(self):
        content = "batiment_nom;siren_data;site_id_data;site_nom\nBâtiment A;123456789;SITE_001;École Test\n"
        rows = parse_csv(content.encode("utf-8"))
        assert len(rows) == 1
        assert rows[0]["batiment_nom"] == "Bâtiment A"
        assert rows[0]["siren_data"] == "123456789"

    def test_utf8_bom(self):
        # Simulate a file that starts with a UTF-8 BOM (bytes: EF BB BF)
        # Encode the CSV content and prepend the BOM bytes
        csv_content = "batiment_nom;siren_data;site_id_data;site_nom\nBâtiment A;123456789;SITE_001;Test\n"
        file_bytes = b"\xef\xbb\xbf" + csv_content.encode("utf-8")
        rows = parse_csv(file_bytes)
        assert len(rows) == 1
        assert rows[0]["batiment_nom"] == "Bâtiment A"

    def test_empty_file_raises(self):
        content = "batiment_nom;siren_data;site_id_data;site_nom\n"
        with pytest.raises(SiteImportValidationError, match="vide"):
            parse_csv(content.encode("utf-8"))

    def test_skip_empty_rows(self):
        content = "batiment_nom;siren_data;site_id_data;site_nom\nBâtiment A;123456789;SITE_001;Test\n;;;\n"
        rows = parse_csv(content.encode("utf-8"))
        assert len(rows) == 1

    def test_strips_whitespace(self):
        content = "batiment_nom ; siren_data ; site_id_data ; site_nom\n Bâtiment A ; 123456789 ; SITE_001 ; Test \n"
        rows = parse_csv(content.encode("utf-8"))
        assert len(rows) == 1
        assert rows[0]["batiment_nom"] == "Bâtiment A"
        assert rows[0]["siren_data"] == "123456789"

    def test_row_with_more_values_than_columns_raises(self):
        """An unquoted ';' in a cell adds an extra value to the row: the file
        must be rejected with an actionable message (instead of a 500)."""
        content = (
            "batiment_nom;siren_data;site_id_data;site_nom\n"
            "Bâtiment A;123456789;SITE_001;Test;RNB_A;RNB_B\n"
        )
        with pytest.raises(SiteImportValidationError, match="guillemets"):
            parse_csv(content.encode("utf-8"))

    def test_quoted_semicolon_in_cell_is_allowed(self):
        """A quoted cell may hold ';'-separated values without breaking the row."""
        content = (
            "batiment_nom;siren_data;site_id_data;site_nom;rnb_data\n"
            'Bâtiment A;123456789;SITE_001;Test;"RNB_A;RNB_B"\n'
        )
        rows = parse_csv(content.encode("utf-8"))
        assert len(rows) == 1
        assert rows[0]["rnb_data"] == "RNB_A;RNB_B"


class TestValidateColumns:
    """Tests for validate_columns function."""

    def test_all_required_present(self):
        validate_columns(
            {
                "batiment_nom",
                "siren",
                "site_nom",
                "site_adresse",
                "site_code_postal",
                "extra_col",
            }
        )

    def test_missing_column_raises(self):
        with pytest.raises(
            SiteImportValidationError, match="Colonnes obligatoires manquantes"
        ):
            validate_columns({"batiment_nom", "siren"})

    def test_missing_single(self):
        with pytest.raises(SiteImportValidationError, match="batiment_nom"):
            validate_columns({"siren", "site_id_data", "site_nom"})


class TestMergeBatimentRows:
    """Tests for merge_batiment_rows function."""

    def test_merge_single_row(self):
        """
        GIVEN a single row with user, BDNB and resolved-address columns filled
        WHEN merge_batiment_rows runs
        THEN every batiment field is merged, with user columns taking priority
        """
        # GIVEN a single fully-populated row
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "usage_principal": "ecole",
                "annee_construction": "1980",
                "surface_plancher": "500.5",
                "est_chauffe_refroidi": "TRUE",
                "Chauffé / refroidi": "TRUE",
                "est_occupation_totale": "TRUE",
                "proprietaire_batiment": "123456789",
                "siren_proprietaire": "111111111",
                "siren_occupant": "987654321",
                "occupant_principal_data": "École",
                "bdnb_rel_batiment_groupe_adresse_geom_bat_adresse": "",
                "ban_result_id_resolved": "94033_6216_00009",
                "bat_adresse": "1 Rue de la Paix",
                "bat_code_postal": "75001",
                "commune": "Paris",
                "rnb_id": "RNB123",
                "niveau_hpe": "en_cours",
                "reference_audit": "AUDIT-001",
                "site_source_id": "SRC_001",
            }
        ]

        # WHEN merging the rows
        merged = merge_batiment_rows(rows)

        # THEN every field is merged as expected
        assert merged["nom"] == "Bâtiment A"
        assert merged["usage_principal"] == "ecole"
        assert merged["annee_construction"] == 1980
        assert merged["surface_plancher"] == 500.5
        assert merged["est_chauffe_refroidi"] is True
        assert merged["est_occupation_totale"] is True
        assert merged["siren_proprietaire"] == "123456789"
        assert merged["siren_occupant"] == "987654321"
        assert merged["adresse_principale_id_data"] == "94033_6216_00009"
        assert merged["adresse_label_import"] == "1 Rue de la Paix"
        assert merged["code_postal_import"] == "75001"
        assert merged["nom_commune_import"] == "Paris"
        assert merged["rnbs_import"] == "RNB123"
        assert merged["_rnb_id_retenu"] == set()
        assert merged["niveau_hpe"] == "en_cours"
        assert merged["reference_audit"] == "AUDIT-001"

    def test_merge_address_uses_ban_result_id_resolved(self):
        """
        GIVEN a row with ban_result_id_resolved set (the algo-arbitrated BAN key)
              alongside the raw ban_result_id and adresse_principale_id
        WHEN merge_batiment_rows runs
        THEN adresse_principale_id_data is taken from ban_result_id_resolved only,
             ignoring the other address columns
        """
        # GIVEN a row whose resolved column differs from the raw/enriched ones
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "ban_result_id_resolved": "31499_0221_00003",
                "ban_result_id": "31499_0221",  # raw, street-level, ignored
                "adresse_principale_id": "31499_9999_00099",  # enriched, ignored
                "site_source_id": "SRC_001",
            }
        ]

        # WHEN merging the rows
        merged = merge_batiment_rows(rows)

        # THEN the resolved column is used as the address key
        assert merged["adresse_principale_id_data"] == "31499_0221_00003"

    def test_merge_address_none_when_ban_result_id_resolved_empty(self):
        """
        GIVEN ban_result_id_resolved empty or absent (the algo could not resolve
              a usable address) even though other address columns are filled
        WHEN merge_batiment_rows runs
        THEN adresse_principale_id_data is None — no fallback to the raw/enriched
             columns
        """
        # GIVEN the resolved column is empty but other columns are filled
        # WHEN merging the rows
        merged = merge_batiment_rows(
            [
                {
                    "batiment_nom": "Bâtiment A",
                    "ban_result_id_resolved": "",
                    "ban_result_id": "31533_0031",
                    "adresse_principale_id": "31533_0031_00001",
                    "site_source_id": "SRC_001",
                }
            ]
        )
        # THEN no address is set — no fallback to raw/enriched columns
        assert merged["adresse_principale_id_data"] is None

        # GIVEN the resolved column is absent entirely (older files)
        # WHEN merging the rows
        merged = merge_batiment_rows(
            [
                {
                    "batiment_nom": "Bâtiment A",
                    "adresse_principale_id": "31533_0031_00001",
                    "site_source_id": "SRC_001",
                }
            ]
        )
        # THEN no address is set and no error is raised
        assert merged["adresse_principale_id_data"] is None

    def test_merge_multiple_rows_takes_first_non_empty(self):
        """
        GIVEN several rows for the same batiment with values spread across rows
        WHEN merge_batiment_rows runs
        THEN each field takes the first non-empty value, user columns winning
        """
        # GIVEN two rows where user and BDNB values are split across the rows
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "usage_principal": "",
                "Typologie bâtiment": "Écoles (maternelle / primaire) 🎒",
                "surface_plancher": "",
                "Surface plancher (m²)": "300",
                "est_chauffe_refroidi": "",
                "Chauffé / refroidi": "TRUE",
                "est_occupation_totale": "",
                "bdnb_rel_batiment_groupe_adresse_geom_bat_adresse": "",
                "ban_result_id_resolved": "",
                "site_source_id": "SRC_001",
            },
            {
                "batiment_nom": "Bâtiment A",
                "usage_principal": "ecole",
                "Typologie bâtiment": "",
                "surface_plancher": "500.5",
                "Surface plancher (m²)": "",
                "est_chauffe_refroidi": "FALSE",
                "Chauffé / refroidi": "",
                "est_occupation_totale": "TRUE",
                "bdnb_rel_batiment_groupe_adresse_geom_bat_adresse": "",
                "ban_result_id_resolved": "94033_6216_00009",
                "site_source_id": "SRC_001",
            },
        ]

        # WHEN merging the rows
        merged = merge_batiment_rows(rows)

        # THEN each field takes the first non-empty value; user columns win
        assert merged["usage_principal"] == "ecole"  # from Typologie in row 1
        assert merged["surface_plancher"] == 300.0  # user "Surface plancher (m²)" row 1
        assert merged["est_chauffe_refroidi"] is True  # user "Chauffé / refroidi" row 1
        assert merged["est_occupation_totale"] is True  # row 2 (BDNB-only field)
        assert merged["adresse_principale_id_data"] == "94033_6216_00009"  # row 2

    def test_merge_typology_priority_over_usage_principal(self):
        """Typologie bâtiment takes priority over usage_principal."""
        rows = [
            {
                "batiment_nom": "Bâtiment B",
                "usage_principal": "ecole",
                "Typologie bâtiment": "Écoles (maternelle / primaire) 🎒",
                "site_source_id": "SRC_002",
            }
        ]
        merged = merge_batiment_rows(rows)
        # Typologie wins over usage_principal
        assert merged["usage_principal"] == "ecole"

    def test_merge_unrecognized_typologie_tracks_raw_value(self):
        """
        GIVEN: A row with an unrecognized Typologie bâtiment and no BDNB usage
        WHEN: merge_batiment_rows is called
        THEN: No usage is resolved and the raw value is kept for the warning
        """
        rows = [
            {
                "batiment_nom": "Bâtiment E",
                "Typologie bâtiment": "carré",
                "usage_principal": "",
                "site_source_id": "SRC_005",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged.get("usage_principal") is None
        assert merged["_raw_usage_principal"] == "carré"

    def test_merge_unrecognized_typologie_falls_back_to_valid_bdnb(self):
        """
        GIVEN: A row with an unrecognized Typologie bâtiment but a valid BDNB usage
        WHEN: merge_batiment_rows is called
        THEN: The BDNB usage is used and no raw value is tracked
        """
        rows = [
            {
                "batiment_nom": "Bâtiment F",
                "Typologie bâtiment": "carré",
                "usage_principal": "ecole",
                "site_source_id": "SRC_006",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["usage_principal"] == "ecole"
        assert "_raw_usage_principal" not in merged

    def test_merge_invalid_bdnb_usage_tracks_raw_value(self):
        """
        GIVEN: A row with no Typologie bâtiment and an invalid BDNB usage
        WHEN: merge_batiment_rows is called
        THEN: No usage is resolved and the raw value is kept for the warning
        """
        rows = [
            {
                "batiment_nom": "Bâtiment G",
                "Typologie bâtiment": "",
                "usage_principal": "carré",
                "site_source_id": "SRC_007",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged.get("usage_principal") is None
        assert merged["_raw_usage_principal"] == "carré"

    def test_merge_missing_usage_tracks_nothing(self):
        """
        GIVEN: A row with neither Typologie bâtiment nor BDNB usage
        WHEN: merge_batiment_rows is called
        THEN: No usage is resolved and no raw value is tracked (silent default)
        """
        rows = [
            {
                "batiment_nom": "Bâtiment H",
                "Typologie bâtiment": "",
                "usage_principal": "",
                "site_source_id": "SRC_008",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged.get("usage_principal") is None
        assert "_raw_usage_principal" not in merged

    def test_merge_annee_construction_fallback(self):
        """When annee_construction is empty, fallback to Année de construction."""
        rows = [
            {
                "batiment_nom": "Bâtiment C",
                "annee_construction": "",
                "Année de construction": "1995",
                "site_source_id": "SRC_003",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["annee_construction"] == 1995

    def test_merge_surface_fallback(self):
        """When surface_plancher is empty, fallback to Surface plancher (m²)."""
        rows = [
            {
                "batiment_nom": "Bâtiment D",
                "surface_plancher": "",
                "Surface plancher (m²)": "250.0",
                "site_source_id": "SRC_004",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["surface_plancher"] == 250.0

    def test_merge_surface_zero_is_null(self):
        """Surface 0 → NULL (business rule)."""
        rows = [
            {
                "batiment_nom": "Bâtiment E",
                "surface_plancher": "0",
                "site_source_id": "SRC_005",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["surface_plancher"] is None

    def test_merge_chauffe_refroidi_comes_from_the_user_column(self):
        """
        GIVEN: A row whose user-entered "Chauffé / refroidi" is filled
        WHEN: merge_batiment_rows is called
        THEN: The flag takes the user-entered value
        """
        rows = [
            {
                "batiment_nom": "Bâtiment F",
                "est_chauffe_refroidi": "",
                "Chauffé / refroidi": "TRUE",
                "site_source_id": "SRC_006",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["est_chauffe_refroidi"] is True

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("✅ Oui", True),
            ("❌ Non", False),
            ("VRAI", True),
            ("FAUX", False),
            ("1", True),
            ("0", False),
            ("Non précisé", None),
            ("Non renseigné", None),
        ],
    )
    def test_merge_chauffe_refroidi_parses_bool_synonyms(
        self, raw: str, expected: bool | None
    ):
        """
        GIVEN: A user-entered "Chauffé / refroidi" value using a French
               spreadsheet spelling (with or without emoji), or one of the
               "not filled in" spellings of the three-valued field
        WHEN: merge_batiment_rows is called
        THEN: The value is parsed as the corresponding boolean, None for
              "not filled in"
        """
        rows = [
            {
                "batiment_nom": "Bâtiment F",
                "est_chauffe_refroidi": "",
                "Chauffé / refroidi": raw,
                "site_source_id": "SRC_006",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["est_chauffe_refroidi"] is expected

    def test_merge_annee_construction_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "Année de construction" wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment C",
                "annee_construction": "1980",
                "Année de construction": "1999",
                "site_source_id": "SRC_003",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["annee_construction"] == 1999

    def test_merge_surface_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "Surface plancher (m²)" wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment D",
                "surface_plancher": "1000.0",
                "Surface plancher (m²)": "500.0",
                "site_source_id": "SRC_004",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["surface_plancher"] == 500.0

    def test_merge_chauffe_refroidi_ignores_the_bdnb_column(self):
        """
        GIVEN: Only the BDNB-enriched est_chauffe_refroidi column is filled
        WHEN: merge_batiment_rows is called
        THEN: The flag is not filled in (None): the BDNB value is not a
              declaration of the user
        """
        rows = [
            {
                "batiment_nom": "Bâtiment F",
                "est_chauffe_refroidi": "TRUE",
                "Chauffé / refroidi": "",
                "site_source_id": "SRC_006",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["est_chauffe_refroidi"] is None

    def test_merge_siren_proprietaire_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "proprietaire_batiment" SIREN wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment P",
                "siren_proprietaire": "111111111",
                "proprietaire_batiment": "999999999",
                "site_source_id": "SRC_010",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["siren_proprietaire"] == "999999999"

    def test_merge_siren_occupant_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "occupant" SIREN wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment O",
                "siren_occupant": "222222222",
                "occupant": "888888888",
                "site_source_id": "SRC_011",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["siren_occupant"] == "888888888"

    def test_merge_niveau_hpe_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "HPE" level wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment HPE",
                "niveau_hpe": "atteint",
                "HPE": "non_atteint",
                "site_source_id": "SRC_012",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["niveau_hpe"] == "non_atteint"

    def test_merge_reference_audit_user_wins_over_bdnb(self):
        """
        GIVEN: Both the user column and the BDNB column are filled
        WHEN: merge_batiment_rows is called
        THEN: The user-entered "HPE — Réf. audit" wins
        """
        rows = [
            {
                "batiment_nom": "Bâtiment RA",
                "reference_audit": "REF_BDNB",
                "HPE — Réf. audit": "REF_INPUT",
                "site_source_id": "SRC_013",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["reference_audit"] == "REF_INPUT"

    def test_merge_default_niveau_hpe(self):
        """When niveau_hpe is empty, default to 'non_renseigne'."""
        rows = [
            {
                "batiment_nom": "Bâtiment G",
                "niveau_hpe": "",
                "site_source_id": "SRC_007",
            }
        ]
        merged = merge_batiment_rows(rows)
        assert merged["niveau_hpe"] == "non_renseigne"

    def test_merge_hpe_dates(self):
        rows = [
            {
                "batiment_nom": "Bâtiment H",
                "HPE — Date audit": "2024-01-15",
                "HPE — Date visée": "2025-06-30",
                "HPE — Date atteinte": "",
                "site_source_id": "SRC_008",
            }
        ]
        from datetime import date

        merged = merge_batiment_rows(rows)
        assert merged["date_realisation_audit"] == date(2024, 1, 15)
        assert merged["date_envisagee_atteinte_hpe"] == date(2025, 6, 30)
        assert merged["date_atteinte_hpe"] is None

    def test_merge_empty_rows_returns_defaults(self):
        rows: list[dict[str, str]] = [{}]
        merged = merge_batiment_rows(rows)
        assert merged["nom"] == ""
        assert merged["niveau_hpe"] == "non_renseigne"
        assert merged["adresse_principale_id_data"] is None
        assert merged["rnbs_import"] is None
        assert merged["_rnb_id_retenu"] == set()
        assert merged["_rnb_ids_rejetes"] == []

    def test_merge_aggregates_rnb_ids(self):
        """rnbs_import aggregates all unique rnb_id across merged rows."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id": "RNB_A",
                "rnb_id_retenu": "RNB_RES_A",
                "site_source_id": "SRC_009",
            },
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id": "RNB_B",
                "rnb_id_retenu": "RNB_RES_B",
                "site_source_id": "SRC_009",
            },
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id": "RNB_A",  # duplicate
                "rnb_id_retenu": "RNB_RES_A",  # duplicate
                "site_source_id": "SRC_009",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["rnbs_import"] == "RNB_A\nRNB_B"
        assert merged["_rnb_id_retenu"] == {"RNB_RES_A", "RNB_RES_B"}

    def test_merge_rnb_id_retenu_legacy_cand_rnb_id_still_accepted(self):
        """Backward compat: the pre-rename `cand_rnb_id` column is still read."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "cand_rnb_id": "RNB_RES_LEGACY",
                "site_source_id": "SRC_010",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"RNB_RES_LEGACY"}

    def test_merge_rnb_id_retenu_takes_precedence_over_legacy_column(self):
        """When both columns are filled on a row, the new name wins."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": "RNB_RES_NEW",
                "cand_rnb_id": "RNB_RES_LEGACY",
                "site_source_id": "SRC_011",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"RNB_RES_NEW"}

    def test_merge_rnb_id_retenu_falls_back_to_legacy_when_new_is_empty(self):
        """Rows of a mixed file fall back to `cand_rnb_id` when the new
        `rnb_id_retenu` cell is empty."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": "",
                "cand_rnb_id": "RNB_RES_LEGACY",
                "site_source_id": "SRC_012",
            },
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": "RNB_RES_NEW",
                "cand_rnb_id": "",
                "site_source_id": "SRC_012",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"RNB_RES_NEW", "RNB_RES_LEGACY"}

    def test_merge_rnb_id_retenu_splits_semicolon_separated_ids(self):
        """A `rnb_id_retenu` cell may list several RNB ids separated by ';'.

        Regression: the whole cell used to be stored as a single identifier,
        which overflowed the `batiment_rnb.rnb_id` column and aborted the
        import of the whole OP (the 2026-09-11 mass-import file lists up to
        9 RNB ids in one cell).
        """
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": "W3FXS2EB38EM;AD82VCREHVCQ;EM5RMY42DTV9",
                "site_source_id": "SRC_013",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {
            "W3FXS2EB38EM",
            "AD82VCREHVCQ",
            "EM5RMY42DTV9",
        }
        assert merged["_rnb_ids_rejetes"] == []

    def test_merge_rnb_id_retenu_splits_legacy_cand_rnb_id_cell(self):
        """The legacy `cand_rnb_id` column is split the same way."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "cand_rnb_id": "RNB_RES_A;RNB_RES_B",
                "site_source_id": "SRC_014",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"RNB_RES_A", "RNB_RES_B"}

    def test_merge_rnb_id_retenu_deduplicates_and_trims_parts(self):
        """Parts are trimmed and deduplicated across merged rows."""
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": " W3FXS2EB38EM ;AD82VCREHVCQ",
                "site_source_id": "SRC_015",
            },
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": "W3FXS2EB38EM;",
                "site_source_id": "SRC_015",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"W3FXS2EB38EM", "AD82VCREHVCQ"}

    def test_merge_rnb_id_retenu_rejects_identifier_too_long_to_store(self):
        """An identifier that cannot fit in `batiment_rnb.rnb_id` is dropped
        and reported, instead of aborting the whole OP import."""
        too_long = "A" * (RNB_ID_MAX_LENGTH + 1)
        rows = [
            {
                "batiment_nom": "Bâtiment I",
                "rnb_id_retenu": f"W3FXS2EB38EM;{too_long}",
                "site_source_id": "SRC_016",
            },
        ]
        merged = merge_batiment_rows(rows)
        assert merged["_rnb_id_retenu"] == {"W3FXS2EB38EM"}
        assert merged["_rnb_ids_rejetes"] == [too_long]

    def test_rnb_id_max_length_matches_model_column(self):
        """The guard constant must stay in sync with the DB column."""
        assert RNB_ID_MAX_LENGTH == BatimentRNB.rnb_id.type.length


# ---------------------------------------------------------------------------
# Tests for usage typologie helpers
# ---------------------------------------------------------------------------


class TestRemoveEmojis:
    """Tests for _remove_emojis."""

    def test_no_emoji_unchanged(self):
        assert _remove_emojis("Administratif et bureaux") == "Administratif et bureaux"

    def test_emoji_removed(self):
        result = _remove_emojis("Administratif et bureaux 🏢")
        assert result == "Administratif et bureaux"

    def test_only_emoji_returns_empty(self):
        result = _remove_emojis("🏢")
        assert result == ""

    def test_multiple_emojis(self):
        result = _remove_emojis("🎒 Écoles (maternelle / primaire) 🎒")
        assert result == "Écoles (maternelle / primaire)"

    def test_empty_string(self):
        assert _remove_emojis("") == ""


class TestNormalizeUsageLabel:
    """Tests for _normalize_usage_label."""

    def test_lowercase(self):
        assert _normalize_usage_label("Administratif et bureaux") == (
            "administratif et bureaux"
        )

    def test_emoji_removed(self):
        assert _normalize_usage_label("Logement 🏠") == "logement"

    def test_accent_stripping(self):
        assert _normalize_usage_label("Écoles (maternelle / primaire)") == (
            "ecoles (maternelle / primaire)"
        )

    def test_slash_normalization(self):
        result = _normalize_usage_label("Bibliothèque/Médiathèque")
        assert result == "bibliotheque / mediatheque"

    def test_ellipsis_normalization(self):
        # The ellipsis character … is kept as-is after NFKD normalization
        result = _normalize_usage_label(
            "Équipement culturel (théâtre, musées, salle de spectacle…)"
        )
        assert "equipement culturel (theatre, musees, salle de spectacle" in result

    def test_whitespace_collapse(self):
        result = _normalize_usage_label("  Salle   des  Fêtes  /  Salle  Polyvalente  ")
        assert result == "salle des fetes / salle polyvalente"


class TestParseUsageFromTypologie:
    """Tests for _parse_usage_from_typologie."""

    def test_exact_match(self):
        assert (
            _parse_usage_from_typologie("Administratif et bureaux") == "administratif"
        )

    def test_match_with_emoji(self):
        assert (
            _parse_usage_from_typologie("Administratif et bureaux 🏢")
            == "administratif"
        )

    def test_match_with_different_case(self):
        assert (
            _parse_usage_from_typologie("ADMINISTRATIF ET BUREAUX") == "administratif"
        )

    def test_cultuel_short_form(self):
        assert _parse_usage_from_typologie("Cultuel") == "cultuel"

    def test_cultuel_long_form(self):
        assert _parse_usage_from_typologie("Lieux de culte") == "cultuel"

    def test_commerce(self):
        assert _parse_usage_from_typologie("Commerce") == "commerce"

    def test_etablissement_sanitaire_new_label(self):
        assert (
            _parse_usage_from_typologie("Établissement sanitaire (dont hôpitaux)")
            == "etablissements_sanitaires"
        )

    def test_etablissements_sanitaires_former_label(self):
        assert (
            _parse_usage_from_typologie("Établissements sanitaires")
            == "etablissements_sanitaires"
        )

    def test_petite_enfance_short(self):
        assert _parse_usage_from_typologie("Petite enfance") == "petite_enfance"

    def test_petite_enfance_long(self):
        assert (
            _parse_usage_from_typologie("Petite enfance (dont crèche)")
            == "petite_enfance"
        )

    def test_piscine_capitalized(self):
        assert _parse_usage_from_typologie("Piscine / Centre aquatique") == "piscine"

    def test_salle_des_fetes(self):
        assert (
            _parse_usage_from_typologie("Salle des Fêtes / Salle Polyvalente")
            == "salle_fetes_polyvalente"
        )

    def test_ecoles(self):
        assert _parse_usage_from_typologie("Écoles (maternelle / primaire)") == "ecole"

    def test_ecoles_with_emoji(self):
        assert (
            _parse_usage_from_typologie("Écoles (maternelle / primaire) 🎒") == "ecole"
        )

    def test_associatif_maps_to_autres(self):
        assert _parse_usage_from_typologie("Associatif") == "autres"

    def test_centre_technique_maps_to_autres(self):
        assert _parse_usage_from_typologie("Centre technique") == "autres"

    def test_unknown_value_returns_none(self):
        assert _parse_usage_from_typologie("Usage Inconnu XYZ") is None

    def test_empty_returns_none(self):
        assert _parse_usage_from_typologie("") is None

    def test_none_returns_none(self):
        assert _parse_usage_from_typologie(None) is None

    def test_whitespace_only_returns_none(self):
        assert _parse_usage_from_typologie("   ") is None


class TestCleanPdlIdentifier:
    """Tests for _clean_pdl_identifier helper."""

    def test_electricite_strips_dot_zero(self):
        """Float-formatted electricite PDL: '50002407698710.0' → '50002407698710'."""
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("50002407698710.0", EnergyTypeEnum.electricite)
        assert result == "50002407698710"

    def test_gaz_naturel_strips_dot_zero(self):
        """Float-formatted gaz naturel PDL: '23103328466459.0' → '23103328466459'."""
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("23103328466459.0", EnergyTypeEnum.gaz_naturel)
        assert result == "23103328466459"

    def test_electricite_keeps_non_float(self):
        """Non-float electricite PDL is kept as-is."""
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("PRM123456789", EnergyTypeEnum.electricite)
        assert result == "PRM123456789"

    def test_other_types_not_cleaned(self):
        """Non-network PDL identifiers are not modified."""
        from app.enums.energy_type import EnergyTypeEnum

        # bois_buches and fioul_domestique should stay as-is
        result = _clean_pdl_identifier("23103328466459.0", EnergyTypeEnum.bois_buches)
        assert result == "23103328466459.0"

        result = _clean_pdl_identifier(
            "50002407698710.0", EnergyTypeEnum.fioul_domestique
        )
        assert result == "50002407698710.0"

    def test_rcu_not_cleaned(self):
        """RCU PDL identifiers are not modified."""
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("12345.0", EnergyTypeEnum.rcu)
        assert result == "12345.0"

    def test_dot_zero_with_non_digit_prefix_not_cleaned(self):
        """Only strips '.0' when the rest is all digits (like a float-formatted int)."""
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("ABC123.0", EnergyTypeEnum.electricite)
        # Not all digits before ".0", so kept as-is
        assert result == "ABC123.0"

    def test_internal_spaces_removed_for_numeric_electricite(self):
        """
        GIVEN: An electricite identifier with Excel thousand-separator spaces
        WHEN: _clean_pdl_identifier is called
        THEN: Spaces are removed, yielding the full numeric identifier
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("23 144 572 990 424", EnergyTypeEnum.electricite)
        assert result == "23144572990424"

    def test_internal_spaces_removed_for_numeric_gaz(self):
        """
        GIVEN: A gaz identifier with Excel thousand-separator spaces
        WHEN: _clean_pdl_identifier is called
        THEN: Spaces are removed, yielding the full numeric identifier
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("231 421 128 402 44", EnergyTypeEnum.gaz_naturel)
        assert result == "23142112840244"

    def test_non_breaking_spaces_removed_for_numeric_identifier(self):
        """
        GIVEN: An identifier using NBSP/NNBSP as thousand separators
        WHEN: _clean_pdl_identifier is called
        THEN: All whitespace variants are removed
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier(
            "23\u00a0144\u202f572\u00a0990\u202f424", EnergyTypeEnum.electricite
        )
        assert result == "23144572990424"

    def test_spaced_float_formatted_identifier_cleaned(self):
        """
        GIVEN: An identifier with both spaces and a float '.0' suffix
        WHEN: _clean_pdl_identifier is called
        THEN: Both artifacts are removed
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier(
            "50 002 407 698 710.0", EnergyTypeEnum.electricite
        )
        assert result == "50002407698710"

    def test_spaces_kept_when_result_not_numeric(self):
        """
        GIVEN: An identifier with spaces whose de-spaced form is not all digits
        WHEN: _clean_pdl_identifier is called
        THEN: The value is kept as-is (validation will reject it downstream)
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("PRM 123", EnergyTypeEnum.electricite)
        assert result == "PRM 123"

    def test_spaces_kept_for_non_network_types(self):
        """
        GIVEN: A bois identifier with internal spaces
        WHEN: _clean_pdl_identifier is called
        THEN: The value is not modified (cleaning targets elec/gaz only)
        """
        from app.enums.energy_type import EnergyTypeEnum

        result = _clean_pdl_identifier("12 345 678", EnergyTypeEnum.bois_buches)
        assert result == "12 345 678"


class TestValidatePdlIdentifier:
    """Tests for _validate_pdl_identifier helper."""

    def test_scientific_notation_french_rejected(self):
        """
        GIVEN: A French Excel scientific-notation identifier ('2,3103E13')
        WHEN: _validate_pdl_identifier is called for electricite
        THEN: A rejection message mentioning scientific notation is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("2,3103E13", EnergyTypeEnum.electricite)
        assert message is not None
        assert "notation scientifique" in message
        assert "2,3103E13" in message

    def test_scientific_notation_french_with_plus_sign_rejected(self):
        """
        GIVEN: The exact production case '2,3103E+13' (French comma + plus sign)
        WHEN: _validate_pdl_identifier is called for gaz naturel
        THEN: A rejection message mentioning scientific notation is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("2,3103E+13", EnergyTypeEnum.gaz_naturel)
        assert message is not None
        assert "notation scientifique" in message
        assert "2,3103E+13" in message

    def test_scientific_notation_english_rejected(self):
        """
        GIVEN: An English Excel scientific-notation identifier ('2.3103E+13')
        WHEN: _validate_pdl_identifier is called for gaz naturel
        THEN: A rejection message mentioning scientific notation is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("2.3103E+13", EnergyTypeEnum.gaz_naturel)
        assert message is not None
        assert "notation scientifique" in message

    def test_scientific_notation_without_separator_rejected(self):
        """
        GIVEN: A scientific-notation identifier with integer mantissa ('5E13')
        WHEN: _validate_pdl_identifier is called for electricite
        THEN: A rejection message mentioning scientific notation is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("5E13", EnergyTypeEnum.electricite)
        assert message is not None
        assert "notation scientifique" in message

    def test_scientific_notation_rejected_for_off_network_types(self):
        """
        GIVEN: A scientific-notation identifier in an off-network column
        WHEN: _validate_pdl_identifier is called for bois
        THEN: It is rejected too (the filter applies to every energy type)
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("2,3103E13", EnergyTypeEnum.bois_buches)
        assert message is not None
        assert "notation scientifique" in message

    def test_valid_fourteen_digit_identifier_accepted(self):
        """
        GIVEN: A full 14-digit PRM identifier
        WHEN: _validate_pdl_identifier is called for electricite
        THEN: The identifier is accepted (None returned)
        """
        from app.enums.energy_type import EnergyTypeEnum

        assert (
            _validate_pdl_identifier("23103038985389", EnergyTypeEnum.electricite)
            is None
        )

    def test_valid_alphanumeric_identifier_accepted(self):
        """
        GIVEN: An alphanumeric local-distributor identifier
        WHEN: _validate_pdl_identifier is called for gaz naturel
        THEN: The identifier is accepted (None returned)
        """
        from app.enums.energy_type import EnergyTypeEnum

        assert (
            _validate_pdl_identifier("PCE987654321", EnergyTypeEnum.gaz_naturel) is None
        )

    def test_internal_space_rejected_for_electricite(self):
        """
        GIVEN: An identifier with an internal space and non-digit characters
        WHEN: _validate_pdl_identifier is called for electricite
        THEN: A generic invalid-identifier message is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("PRM 123", EnergyTypeEnum.electricite)
        assert message is not None
        assert "invalide" in message
        assert "PRM 123" in message

    def test_too_short_identifier_rejected_for_electricite(self):
        """
        GIVEN: An identifier shorter than the 5-character pattern minimum
        WHEN: _validate_pdl_identifier is called for electricite
        THEN: A generic invalid-identifier message is returned
        """
        from app.enums.energy_type import EnergyTypeEnum

        message = _validate_pdl_identifier("AB", EnergyTypeEnum.electricite)
        assert message is not None
        assert "invalide" in message

    def test_no_pattern_constraint_for_rcu(self):
        """
        GIVEN: A free-form RCU identifier that would fail the elec/gaz pattern
        WHEN: _validate_pdl_identifier is called for rcu
        THEN: The identifier is accepted (only elec/gaz have a format pattern)
        """
        from app.enums.energy_type import EnergyTypeEnum

        assert _validate_pdl_identifier("RCU 1.2", EnergyTypeEnum.rcu) is None


class TestCollectPdlData:
    """Tests for _collect_pdl_data helper."""

    def test_no_pdl_columns(self):
        """When no PDL columns have values, returns empty list."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "",
                "N° compteur gaz": "",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert result == []

    def test_single_electricite_pdl(self):
        """Extracts a single electricite PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM123456789",
                "Compteur comm. (elec)": "TRUE",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "electricite"
        assert result[0]["pdl_identifier"] == "PRM123456789"
        assert result[0]["est_communicant"] is True
        assert result[0]["unit"] == "kwh"

    def test_single_gaz_pdl(self):
        """Extracts a single gaz naturel PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur gaz": "PCE123456789",
                "Compteur comm. (gaz)": "FALSE",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "gaz_naturel"
        assert result[0]["pdl_identifier"] == "PCE123456789"
        assert result[0]["est_communicant"] is False
        assert result[0]["unit"] == "kwh"

    def test_rcu_pdl(self):
        """Extracts an RCU PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° Réseau de chaleur urbain": "RCU123",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "rcu"
        assert result[0]["pdl_identifier"] == "RCU123"
        assert result[0]["unit"] == "kwh"

    def test_rfu_pdl(self):
        """Extracts an RFU PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N°  Réseau de froid urbain": "RFU456",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "rfu"
        assert result[0]["pdl_identifier"] == "RFU456"

    def test_bois_pdl(self):
        """Extracts a bois (off-network) PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N°  Bois (plaquettes, bûches)": "BOIS789",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "bois_buches"
        assert result[0]["pdl_identifier"] == "BOIS789"
        assert result[0]["unit"] == "kwh"

    def test_fioul_pdl(self):
        """Extracts a fioul (off-network) PDL."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N°  Fioul, charbon et autres": "FIOUL012",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["type_energie"].value == "fioul_domestique"
        assert result[0]["pdl_identifier"] == "FIOUL012"

    def test_multiple_pdls_same_row(self):
        """Extracts multiple PDLs from a single row."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111",
                "Compteur comm. (elec)": "TRUE",
                "N° compteur gaz": "PCE222",
                "Compteur comm. (gaz)": "FALSE",
                "N° Réseau de chaleur urbain": "RCU333",
                "N°  Bois (plaquettes, bûches)": "BOIS444",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 4

        # Check each type is present
        type_values = [r["type_energie"].value for r in result]
        assert "electricite" in type_values
        assert "gaz_naturel" in type_values
        assert "rcu" in type_values
        assert "bois_buches" in type_values

    def test_deduplicate_same_identifier(self):
        """Deduplicates identical identifiers across merged rows."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111",
                "Compteur comm. (elec)": "TRUE",
            },
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111",
                "Compteur comm. (elec)": "TRUE",
            },
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["pdl_identifier"] == "PRM111"

    def test_different_identifiers_same_type(self):
        """Different identifiers of same type across rows are both kept."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111",
                "Compteur comm. (elec)": "TRUE",
            },
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM222",
                "Compteur comm. (elec)": "FALSE",
            },
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 2
        identifiers = {r["pdl_identifier"] for r in result}
        assert identifiers == {"PRM111", "PRM222"}

    def test_communicant_unrecognized_value(self):
        """When est_communicant value is unrecognized, it defaults to None."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur gaz": "PCE123",
                "Compteur comm. (gaz)": "UNKNOWN_VALUE",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        # Unrecognized value is not True nor False → returns None
        assert result[0]["est_communicant"] is None

    def test_communicant_french_emoji_values(self):
        """
        GIVEN: Communicant columns using French spreadsheet spellings
               (e.g. "✅ Oui", "❌ Non")
        WHEN: _collect_pdl_data is called
        THEN: The values are parsed as booleans
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM123456789",
                "Compteur comm. (elec)": "✅ Oui",
                "N° compteur gaz": "PCE987654321",
                "Compteur comm. (gaz)": "❌ Non",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 2
        elec = next(r for r in result if r["type_energie"].value == "electricite")
        gaz = next(r for r in result if r["type_energie"].value == "gaz_naturel")
        assert elec["est_communicant"] is True
        assert gaz["est_communicant"] is False

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("VRAI", True),
            ("FAUX", False),
            ("Oui", True),
            ("Non", False),
            ("1", True),
            ("0", False),
        ],
    )
    def test_communicant_parses_bool_synonyms(self, raw: str, expected: bool):
        """Communicant values use the same boolean synonyms as _parse_bool."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM123456789",
                "Compteur comm. (elec)": raw,
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["est_communicant"] is expected

    def test_all_values_are_strings(self):
        """PDL identifiers are kept as strings (not parsed as int/float)."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "12345678901234",
                "N° compteur gaz": "9876543210",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 2
        for r in result:
            assert isinstance(r["pdl_identifier"], str)

    def test_float_formatted_identifiers_cleaned(self):
        """Float-formatted electricite/gaz PDLs are cleaned of '.0' suffix."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "50002407698710.0",
                "N° compteur gaz": "23103328466459.0",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 2
        elec = next(r for r in result if r["type_energie"].value == "electricite")
        gaz = next(r for r in result if r["type_energie"].value == "gaz_naturel")
        assert elec["pdl_identifier"] == "50002407698710"
        assert gaz["pdl_identifier"] == "23103328466459"

    def test_strips_whitespace(self):
        """PDL identifiers have whitespace stripped."""
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "  PRM123  ",
            }
        ]
        result, _ = _collect_pdl_data(rows)
        assert len(result) == 1
        assert result[0]["pdl_identifier"] == "PRM123"

    def test_scientific_notation_identifier_rejected(self):
        """
        GIVEN: A gaz PDL column holding the Excel artifact '2,3103E+13'
        WHEN: _collect_pdl_data is called
        THEN: No PDL is collected and a reject entry keeps the raw value
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur gaz": "2,3103E+13",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert pdls == []
        assert len(rejects) == 1
        assert rejects[0]["raw"] == "2,3103E+13"
        assert "notation scientifique" in rejects[0]["message"]

    def test_invalid_pattern_identifier_rejected(self):
        """
        GIVEN: An electricite identifier that fails PDL_IDENTIFIER_PATTERN
        WHEN: _collect_pdl_data is called
        THEN: No PDL is collected and a reject entry keeps the raw value
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM/123",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert pdls == []
        assert len(rejects) == 1
        assert rejects[0]["raw"] == "PRM/123"
        assert "invalide" in rejects[0]["message"]

    def test_rejects_deduplicated_across_rows(self):
        """
        GIVEN: The same invalid identifier repeated on several merged rows
        WHEN: _collect_pdl_data is called
        THEN: Only one reject entry is produced
        """
        rows = [
            {"batiment_nom": "Bâtiment A", "N° compteur gaz": "2,3103E+13"},
            {"batiment_nom": "Bâtiment A", "N° compteur gaz": "2,3103E+13"},
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert pdls == []
        assert len(rejects) == 1

    def test_valid_and_invalid_identifiers_mixed(self):
        """
        GIVEN: One valid and one scientific-notation identifier on the batiment
        WHEN: _collect_pdl_data is called
        THEN: The valid PDL is collected and the invalid one is rejected
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "23103038985389",
                "N° compteur gaz": "2,3103E+13",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert len(pdls) == 1
        assert pdls[0]["pdl_identifier"] == "23103038985389"
        assert len(rejects) == 1
        assert rejects[0]["raw"] == "2,3103E+13"

    def test_spaced_numeric_identifier_normalized_and_collected(self):
        """
        GIVEN: A gaz identifier with Excel thousand-separator spaces
        WHEN: _collect_pdl_data is called
        THEN: The identifier is normalized and collected without a reject
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur gaz": "231 421 128 402 44",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert rejects == []
        assert len(pdls) == 1
        assert pdls[0]["pdl_identifier"] == "23142112840244"

    def test_semicolon_separated_identifiers_in_one_cell(self):
        """
        GIVEN: A cell holding several identifiers separated by ';'
        WHEN: _collect_pdl_data is called
        THEN: One PDL is collected per identifier, sharing the est_communicant flag
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111;PRM222; PRM333 ",
                "Compteur comm. (elec)": "TRUE",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert rejects == []
        assert len(pdls) == 3
        assert {p["pdl_identifier"] for p in pdls} == {"PRM111", "PRM222", "PRM333"}
        assert all(p["type_energie"].value == "electricite" for p in pdls)
        assert all(p["est_communicant"] is True for p in pdls)
        assert all(p["unit"] == "kwh" for p in pdls)

    def test_semicolon_separated_identifiers_for_non_network_type(self):
        """
        GIVEN: A RCU cell holding several identifiers separated by ';'
        WHEN: _collect_pdl_data is called
        THEN: One PDL is collected per identifier
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° Réseau de chaleur urbain": "RCU111;RCU222",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert rejects == []
        assert {p["pdl_identifier"] for p in pdls} == {"RCU111", "RCU222"}
        assert all(p["type_energie"].value == "rcu" for p in pdls)

    def test_semicolon_cell_deduplicates_with_other_rows(self):
        """
        GIVEN: Rows where the same identifier appears in a ';' list and alone
        WHEN: _collect_pdl_data is called
        THEN: Identifiers are deduplicated across rows and cells
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111;PRM222",
            },
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM111",
            },
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert rejects == []
        assert len(pdls) == 2
        assert {p["pdl_identifier"] for p in pdls} == {"PRM111", "PRM222"}

    def test_semicolon_cell_float_formatted_parts_cleaned(self):
        """
        GIVEN: A ';' list whose electricite parts carry Excel float artifacts
        WHEN: _collect_pdl_data is called
        THEN: Each part is cleaned individually
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "50002407698710.0; 231 421 128 402 44",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert rejects == []
        assert {p["pdl_identifier"] for p in pdls} == {
            "50002407698710",
            "23142112840244",
        }

    def test_semicolon_cell_only_invalid_part_is_rejected(self):
        """
        GIVEN: A cell mixing a valid and an invalid (scientific notation)
               identifier
        WHEN: _collect_pdl_data is called
        THEN: The valid identifier is collected and only the invalid one is
              reported as a reject
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM123456789;2,3103E+13",
            }
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert len(pdls) == 1
        assert pdls[0]["pdl_identifier"] == "PRM123456789"
        assert len(rejects) == 1
        assert rejects[0]["raw"] == "2,3103E+13"
        assert "notation scientifique" in rejects[0]["message"]

    def test_semicolon_cell_all_parts_rejected_skips_communicant(self):
        """
        GIVEN: A cell whose identifiers are all invalid
        WHEN: _collect_pdl_data is called
        THEN: No PDL is collected and the row's est_communicant value is not
              parsed (legacy behaviour of a fully rejected cell)
        """
        rows = [
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "2,3103E+13;1,23E+10",
                "Compteur comm. (elec)": "TRUE",
            },
            {
                "batiment_nom": "Bâtiment A",
                "N° compteur élec.": "PRM999999999",
            },
        ]
        pdls, rejects = _collect_pdl_data(rows)
        assert len(pdls) == 1
        assert pdls[0]["pdl_identifier"] == "PRM999999999"
        # est_communicant was never parsed: no row with an accepted cell carried it
        assert pdls[0]["est_communicant"] is None
        assert len(rejects) == 2


class TestPartitionParcelleRefs:
    """Tests for _partition_parcelle_refs helper."""

    def test_all_known_refs_are_valid_and_sorted(self):
        """
        GIVEN resolved references all known to the referentiel
        WHEN _partition_parcelle_refs partitions them
        THEN all are returned as valid (sorted) with no reject
        """
        valid, rejects = _partition_parcelle_refs(
            {"44026000AB0807", "44026000AB0670"},
            known_refs={"44026000AB0807", "44026000AB0670"},
            failed_refs=set(),
        )
        assert valid == ["44026000AB0670", "44026000AB0807"]
        assert rejects == []

    def test_unknown_ref_is_rejected_with_unknown_message(self):
        """
        GIVEN a resolved reference unknown to the referentiel
        WHEN _partition_parcelle_refs partitions it
        THEN it is rejected with an "inconnue du référentiel" message
        """
        valid, rejects = _partition_parcelle_refs(
            {"en cours de numerotation"},
            known_refs=set(),
            failed_refs=set(),
        )
        assert valid == []
        assert len(rejects) == 1
        ref, message = rejects[0]
        assert ref == "en cours de numerotation"
        assert "inconnue du référentiel" in message
        assert "en cours de numerotation" in message
        assert "tampon" in message

    def test_failed_ref_is_rejected_with_unverified_message(self):
        """
        GIVEN a resolved reference whose referentiel chunk failed
        WHEN _partition_parcelle_refs partitions it
        THEN it is rejected with a "non vérifiée" message
        """
        valid, rejects = _partition_parcelle_refs(
            {"44026000AB0807"},
            known_refs=set(),
            failed_refs={"44026000AB0807"},
        )
        assert valid == []
        assert len(rejects) == 1
        ref, message = rejects[0]
        assert ref == "44026000AB0807"
        assert "non vérifiée" in message
        assert "44026000AB0807" in message

    def test_mixed_refs_partition_correctly(self):
        """
        GIVEN a mix of known, unknown and failed references
        WHEN _partition_parcelle_refs partitions them
        THEN valid and rejected references are separated with distinct messages
        """
        valid, rejects = _partition_parcelle_refs(
            {"OK_A", "OK_B", "AM 0145 (metropole)", "FAIL_REF"},
            known_refs={"OK_A", "OK_B"},
            failed_refs={"FAIL_REF"},
        )
        assert valid == ["OK_A", "OK_B"]
        messages = dict(rejects)
        assert set(messages) == {"AM 0145 (metropole)", "FAIL_REF"}
        assert "inconnue du référentiel" in messages["AM 0145 (metropole)"]
        assert "non vérifiée" in messages["FAIL_REF"]

    def test_empty_refs_return_empty_partition(self):
        """
        GIVEN no resolved references
        WHEN _partition_parcelle_refs partitions them
        THEN both valid and rejects are empty
        """
        valid, rejects = _partition_parcelle_refs(
            set(), known_refs=set(), failed_refs=set()
        )
        assert valid == []
        assert rejects == []


class TestSplitSemicolonValues:
    """Tests for _split_semicolon_values helper."""

    def test_single_value_returned_unchanged(self):
        """
        GIVEN a cell holding a single value
        WHEN _split_semicolon_values splits it
        THEN the value is returned alone
        """
        assert _split_semicolon_values("35238000BV1027") == ["35238000BV1027"]

    def test_semicolon_separated_values_are_split(self):
        """
        GIVEN a cell holding several values separated by ';'
        WHEN _split_semicolon_values splits it
        THEN every value is returned individually
        """
        assert _split_semicolon_values("BH0227;BH0078") == ["BH0227", "BH0078"]
        assert _split_semicolon_values("ZA49;ZA51;ZA54;ZA56") == [
            "ZA49",
            "ZA51",
            "ZA54",
            "ZA56",
        ]

    def test_values_are_stripped_and_empty_parts_dropped(self):
        """
        GIVEN a cell with whitespace around parts and empty ';' segments
        WHEN _split_semicolon_values splits it
        THEN parts are trimmed and empty segments are dropped
        """
        assert _split_semicolon_values(" A ; ;B;;C ") == ["A", "B", "C"]

    def test_empty_string_returns_empty_list(self):
        assert _split_semicolon_values("") == []

    def test_semicolon_only_returns_empty_list(self):
        assert _split_semicolon_values(";;") == []


class TestImportFileSizeBudget:
    """Upload size budget shared by the JWT and partner import routes.

    A single budget in the service keeps ``POST /api/v1/sites/import`` and its
    partner counterpart (``POST /api/partner/v1/sites/import``) identical.
    """

    def test_accepts_size_at_the_limit(self, monkeypatch):
        """
        GIVEN a budget of 10 bytes
        WHEN a file of exactly 10 bytes is validated
        THEN no error is raised
        """
        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)

        validate_import_file_size_or_raise(10)

    def test_rejects_size_over_the_limit(self, monkeypatch):
        """
        GIVEN a budget of 10 bytes
        WHEN a file of 11 bytes is validated
        THEN SiteImportValidationError is raised with the size in the message
        """
        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)

        with pytest.raises(SiteImportValidationError) as exc_info:
            validate_import_file_size_or_raise(11)

        assert "Fichier trop volumineux (11 octets)" in exc_info.value.message

    async def test_import_rejects_oversized_content_before_touching_the_db(
        self, monkeypatch
    ):
        """
        GIVEN content over the budget
        WHEN import_sites_from_csv is called (no usable db session)
        THEN it fails on the size budget, before any DB access
        """
        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)

        with pytest.raises(SiteImportValidationError):
            await import_sites_from_csv(None, b"x" * 11)


class TestReadImportUpload:
    """The upload reader enforces the budget before buffering anything."""

    @staticmethod
    def _upload(content: bytes, *, size: int | None) -> UploadFile:
        return UploadFile(io.BytesIO(content), size=size, filename="test.csv")

    async def test_returns_the_content_within_budget(self):
        """
        GIVEN a small upload
        WHEN read_import_upload reads it
        THEN its bytes are returned
        """
        content = b"a;b\n1;2\n"

        assert await read_import_upload(self._upload(content, size=len(content))) == (
            content
        )

    async def test_rejects_oversized_declared_size_without_reading(self, monkeypatch):
        """
        GIVEN an upload whose declared size is over the budget
        WHEN read_import_upload runs
        THEN it raises before buffering the file (position still at 0)
        """
        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)
        upload = self._upload(b"x" * 11, size=11)

        with pytest.raises(SiteImportValidationError):
            await read_import_upload(upload)

        assert upload.file.tell() == 0

    async def test_rejects_oversized_content_with_unknown_declared_size(
        self, monkeypatch
    ):
        """
        GIVEN an upload with no declared size but over-budget content
        WHEN read_import_upload reads it
        THEN the content check raises
        """
        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)

        with pytest.raises(SiteImportValidationError):
            await read_import_upload(self._upload(b"x" * 11, size=None))
