"""Unit tests for the pure parts of the DJU refresh orchestration."""

from datetime import date
import logging
from unittest.mock import MagicMock

from app.services.dju_refresh import _check_liveness, previous_month_first_day


def _station(numero, closed=False):
    station = MagicMock()
    station.numero_poste = numero
    station.nom_annexe = f"Station {numero}"
    station.date_active_jusqua = date(2023, 4, 5) if closed else None
    return station


class TestPreviousMonthFirstDay:
    def test_mid_month_and_january(self):
        """GIVEN a date in March and one in January
        WHEN the first day of the previous month is derived
        THEN February 1st and December 1st of the previous year come out."""
        assert previous_month_first_day(date(2026, 3, 15)) == "20260201"
        assert previous_month_first_day(date(2026, 1, 5)) == "20251201"


class TestCheckLiveness:
    def test_silent_and_absent_stations_are_reported(self, caplog):
        """GIVEN a live station, a silent one, an absent one and a closed one
        WHEN the liveness is checked on 2026-02-15
        THEN the silent and absent stations are reported with an error log,
        the closed one is ignored."""
        stations = [
            _station("live"),
            _station("silent"),
            _station("absent"),
            _station("closed", closed=True),
        ]
        last_day = {"live": "20260210", "silent": "20251120"}

        with caplog.at_level(logging.ERROR):
            silent = _check_liveness(stations, last_day, date(2026, 2, 15))

        assert silent == ["silent", "absent"]
        assert sum("no measure since" in r.message for r in caplog.records) == 2

    def test_stations_of_an_unread_file_are_not_silent(self, caplog):
        """GIVEN an absent station whose file could not be read
        WHEN the liveness is checked
        THEN it is not reported: nothing is known about it this time."""
        stations = [_station("live"), _station("unread")]
        last_day = {"live": "20260210"}

        with caplog.at_level(logging.ERROR):
            silent = _check_liveness(
                stations, last_day, date(2026, 2, 15), unscanned={"unread"}
            )

        assert silent == []
        # Only this service: another test's background thread may log meanwhile.
        assert [r for r in caplog.records if r.name == "app.services.dju_refresh"] == []
