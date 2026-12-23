"""Unit tests for the calendar helpers."""

from datetime import date

from app.utils.date import format_date_fr


class TestFormatDateFr:
    def test_spells_the_date_out_in_french(self):
        """GIVEN a date
        WHEN it is formatted for an email
        THEN the month is in French and the first day reads « 1er »
        """
        assert format_date_fr(date(2026, 12, 17)) == "17 décembre 2026"
        assert format_date_fr(date(2027, 1, 1)) == "1er janvier 2027"
        assert format_date_fr(date(2026, 8, 5)) == "5 août 2026"
