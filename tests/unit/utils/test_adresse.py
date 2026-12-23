"""Unit tests for address formatting utilities."""

from app.utils.adresse import format_adresse_ban


class TestFormatAdresseBan:
    """Test suite for format_adresse_ban function."""

    def test_format_short_with_numero_and_nom_voie(self):
        """
        GIVEN numero and nom_voie
        WHEN formatting with short format
        THEN should return "numero nom_voie"
        """
        result = format_adresse_ban(
            numero="13", nom_voie="rue Marcel Cachan", format_type="short"
        )

        assert result == "13 rue Marcel Cachan"

    def test_format_short_with_numero_only(self):
        """
        GIVEN only numero
        WHEN formatting with short format
        THEN should return just the numero
        """
        result = format_adresse_ban(numero="13", format_type="short")

        assert result == "13"

    def test_format_short_with_nom_voie_only(self):
        """
        GIVEN only nom_voie
        WHEN formatting with short format
        THEN should return just the nom_voie
        """
        result = format_adresse_ban(nom_voie="rue Marcel Cachan", format_type="short")

        assert result == "rue Marcel Cachan"

    def test_format_short_with_no_data(self):
        """
        GIVEN no address data
        WHEN formatting with short format
        THEN should return None
        """
        result = format_adresse_ban(format_type="short")

        assert result is None

    def test_format_short_with_numero_rep_nom_voie(self):
        """
        GIVEN numero, rep, and nom_voie
        WHEN formatting with short format
        THEN should return "numero rep nom_voie"
        """
        result = format_adresse_ban(
            numero="13", rep="bis", nom_voie="rue Marcel Cachan", format_type="short"
        )

        assert result == "13 bis rue Marcel Cachan"

    def test_format_short_with_numero_and_rep_only(self):
        """
        GIVEN only numero and rep
        WHEN formatting with short format
        THEN should return "numero rep"
        """
        result = format_adresse_ban(numero="13", rep="ter", format_type="short")

        assert result == "13 ter"

    def test_format_short_with_rep_only(self):
        """
        GIVEN only rep
        WHEN formatting with short format
        THEN should return just the rep
        """
        result = format_adresse_ban(rep="bis", format_type="short")

        assert result == "bis"

    def test_format_full_with_all_fields(self):
        """
        GIVEN all address fields
        WHEN formatting with full format
        THEN should return complete address
        """
        result = format_adresse_ban(
            numero="13",
            nom_voie="rue Marcel Cachan",
            code_postal="49400",
            commune="Saumur",
            format_type="full",
        )

        assert result == "13 rue Marcel Cachan, 49400 Saumur"

    def test_format_full_with_street_only(self):
        """
        GIVEN only street information
        WHEN formatting with full format
        THEN should return street part only
        """
        result = format_adresse_ban(
            numero="13", nom_voie="rue Marcel Cachan", format_type="full"
        )

        assert result == "13 rue Marcel Cachan"

    def test_format_full_with_city_only(self):
        """
        GIVEN only city information
        WHEN formatting with full format
        THEN should return city part only
        """
        result = format_adresse_ban(
            code_postal="49400", commune="Saumur", format_type="full"
        )

        assert result == "49400 Saumur"

    def test_format_full_with_code_postal_only(self):
        """
        GIVEN only postal code
        WHEN formatting with full format
        THEN should return postal code only
        """
        result = format_adresse_ban(code_postal="49400", format_type="full")

        assert result == "49400"

    def test_format_full_with_commune_only(self):
        """
        GIVEN only commune
        WHEN formatting with full format
        THEN should return commune only
        """
        result = format_adresse_ban(commune="Saumur", format_type="full")

        assert result == "Saumur"

    def test_format_full_with_no_data(self):
        """
        GIVEN no address data
        WHEN formatting with full format
        THEN should return None
        """
        result = format_adresse_ban(format_type="full")

        assert result is None

    def test_default_format_is_short(self):
        """
        GIVEN address data without format parameter
        WHEN calling format_adresse_ban
        THEN should use short format by default
        """
        result = format_adresse_ban(numero="13", nom_voie="rue Marcel Cachan")

        assert result == "13 rue Marcel Cachan"

    def test_strips_whitespace(self):
        """
        GIVEN address data with extra whitespace
        WHEN formatting
        THEN should strip extra whitespace
        """
        result = format_adresse_ban(
            numero="  13  ", nom_voie="  rue Marcel Cachan  ", format_type="short"
        )

        assert result == "13 rue Marcel Cachan"

    def test_handles_none_values(self):
        """
        GIVEN explicit None values
        WHEN formatting
        THEN should treat them as missing data
        """
        result = format_adresse_ban(numero=None, nom_voie=None, format_type="short")

        assert result is None
