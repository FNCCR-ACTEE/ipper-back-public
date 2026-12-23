"""Unit tests for CSV / Excel formula injection defenses."""

from datetime import datetime

import pytest

from app.exceptions.validation import CsvFormulaInjectionError
from app.utils.csv_injection import (
    DANGEROUS_LEADING,
    escape_excel_formula,
    validate_no_formula,
)


class TestValidateNoFormula:
    """Input-layer rejection used as a Pydantic BeforeValidator."""

    @pytest.mark.parametrize(
        "dangerous_value",
        [
            '=HYPERLINK("file:///etc/hosts","Open")',
            "=cmd|' /c calc'!A0",
            "+1+1",
            "-2+3",
            "@SUM(A1)",
            "\tinjected",
            "\rinjected",
            "\ninjected",
        ],
    )
    def test_validate_no_formula_raises_on_dangerous_prefix(self, dangerous_value):
        """GIVEN a string starting with a formula trigger
        WHEN validate_no_formula is called
        THEN CsvFormulaInjectionError is raised."""
        with pytest.raises(CsvFormulaInjectionError):
            validate_no_formula(dangerous_value)

    def test_csv_formula_injection_error_is_value_error(self):
        """GIVEN the dedicated CSV-injection exception
        WHEN inspecting its hierarchy
        THEN it is a ValueError so Pydantic converts it into a 422."""
        assert issubclass(CsvFormulaInjectionError, ValueError)

    def test_validate_no_formula_covers_every_dangerous_leading_char(self):
        """GIVEN every documented dangerous leading character
        WHEN validate_no_formula is called
        THEN each one is rejected (regression guard for DANGEROUS_LEADING)."""
        for char in DANGEROUS_LEADING:
            with pytest.raises(CsvFormulaInjectionError):
                validate_no_formula(f"{char}payload")

    @pytest.mark.parametrize(
        "safe_value",
        [
            "Bâtiment A",
            "Mairie de Malakoff",
            "École primaire",
            "123456789",
            "Foo=bar",  # embedded trigger, not leading
            "Two\nlines",  # embedded newline, not leading
            "1, rue de la Paix",
        ],
    )
    def test_validate_no_formula_passes_through_safe_string(self, safe_value):
        """GIVEN a string with no dangerous leading character
        WHEN validate_no_formula is called
        THEN the value is returned unchanged."""
        assert validate_no_formula(safe_value) == safe_value

    def test_validate_no_formula_passes_through_none(self):
        """GIVEN None
        WHEN validate_no_formula is called
        THEN None is returned."""
        assert validate_no_formula(None) is None

    def test_validate_no_formula_passes_through_empty_string(self):
        """GIVEN an empty string
        WHEN validate_no_formula is called
        THEN it is returned unchanged."""
        assert validate_no_formula("") == ""


class TestEscapeExcelFormula:
    """Output-layer neutralization applied to every exported cell."""

    @pytest.mark.parametrize(
        "dangerous_value",
        [
            '=HYPERLINK("file:///etc/hosts","Open")',
            "+1+1",
            "-2+3",
            "@SUM(A1)",
            "\tinjected",
            "\rinjected",
            "\ninjected",
        ],
    )
    def test_escape_prefixes_dangerous_string_with_single_quote(self, dangerous_value):
        """GIVEN a string starting with a formula trigger
        WHEN escape_excel_formula is called
        THEN the result is the original value prefixed with a single quote."""
        result = escape_excel_formula(dangerous_value)

        assert isinstance(result, str)
        assert result == "'" + dangerous_value

    @pytest.mark.parametrize(
        "safe_value",
        [
            "Bâtiment A",
            "Mairie de Malakoff",
            "Foo=bar",
            "Two\nlines",
            "0",
        ],
    )
    def test_escape_returns_safe_string_unchanged(self, safe_value):
        """GIVEN a non-dangerous string
        WHEN escape_excel_formula is called
        THEN the value is returned unchanged."""
        assert escape_excel_formula(safe_value) == safe_value

    @pytest.mark.parametrize(
        "non_string_value",
        [
            None,
            42,
            -42,
            3.14,
            True,
            False,
            datetime(2025, 1, 1, 12, 30),
        ],
    )
    def test_escape_passes_through_non_string_value(self, non_string_value):
        """GIVEN a non-string value
        WHEN escape_excel_formula is called
        THEN the value is returned unchanged (preserves dtype in DataFrames)."""
        assert escape_excel_formula(non_string_value) is non_string_value

    def test_escape_returns_empty_string_unchanged(self):
        """GIVEN an empty string
        WHEN escape_excel_formula is called
        THEN it is returned unchanged (no spurious apostrophe)."""
        assert escape_excel_formula("") == ""
