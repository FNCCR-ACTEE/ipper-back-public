"""Unit tests for the weather station assignment rule."""

import asyncio
from unittest.mock import MagicMock

import httpx
import pytest

from app.services.station_meteo import (
    IGN_NO_DATA,
    IGN_RETRY_WAIT_SECONDS,
    commune_of,
    departement_of,
    fetch_altitudes,
    pick_station,
)


def _station(numero: str, altitude: int, com_part: str | None = None):
    station = MagicMock()
    station.numero_poste = numero
    station.altitude_m = altitude
    station.com_part = com_part
    return station


class TestDepartementOf:
    def test_metropolitan_and_overseas_codes(self):
        """GIVEN INSEE codes of the Ain, Corsica and La Réunion
        WHEN the département is derived
        THEN two characters apply, three overseas."""
        assert departement_of("01089") == "01"
        assert departement_of("2A004") == "2A"
        assert departement_of("97411") == "974"


class TestCommuneOf:
    def test_arrondissement_codes_map_to_their_commune(self):
        """GIVEN INSEE codes of arrondissements of Marseille, Lyon and Paris
        WHEN the commune is derived
        THEN the commune code of the loi littoral list applies, and any other
        code is returned unchanged."""
        assert commune_of("13201") == "13055"
        assert commune_of("13216") == "13055"
        assert commune_of("69381") == "69123"
        assert commune_of("75120") == "75056"
        assert commune_of("13217") == "13217"
        assert commune_of("13055") == "13055"
        assert commune_of("01089") == "01089"


class TestPickStation:
    def test_single_station_wins_whatever_the_site(self):
        """GIVEN a département with one station
        WHEN a coastal site at 1 500 m asks for a station
        THEN it gets that station."""
        only = _station("01089001", 251)
        assert pick_station([only], 1500.0, True) is only

    def test_coastal_commune_gets_the_littoral_station(self):
        """GIVEN a littoral and an inland station
        WHEN the site is in a maritime commune
        THEN the littoral station wins, whatever the altitude."""
        littoral = _station("83137001", 24, "Littoral")
        inland = _station("83073001", 80)
        assert pick_station([littoral, inland], 5.0, True) is littoral

    def test_inland_site_ignores_the_littoral_station(self):
        """GIVEN a littoral station and two inland stations
        WHEN the site is not coastal
        THEN the nearest inland station in altitude wins."""
        littoral = _station("83137001", 24, "Littoral")
        low = _station("83073001", 80)
        high = _station("83061001", 850, "Altitude")
        assert pick_station([littoral, low, high], 626.0, False) is high
        assert pick_station([littoral, low, high], 120.0, False) is low

    def test_unknown_altitude_with_several_inland_stations_gives_nothing(self):
        """GIVEN several inland stations and no altitude (IGN has no data)
        WHEN a station is picked for an inland site
        THEN none is: a default station may not represent the site."""
        littoral = _station("83137001", 24, "Littoral")
        low = _station("83073001", 80)
        high = _station("83061001", 850, "Altitude")
        assert pick_station([littoral, low, high], None, False) is None

    def test_unknown_altitude_with_a_single_inland_station_keeps_it(self):
        """GIVEN a littoral station and one inland station, no altitude
        WHEN a station is picked for an inland site
        THEN the inland station needs no altitude and wins."""
        littoral = _station("83137001", 24, "Littoral")
        inland = _station("83073001", 80)
        assert pick_station([littoral, inland], None, False) is inland

    def test_no_candidate_gives_nothing(self):
        """GIVEN a département without any station
        WHEN a station is picked
        THEN there is none."""
        assert pick_station([], 100.0, False) is None


class TestFetchAltitudes:
    """The IGN service reads the points from the query string, which it caps
    around 8 kB: batches stay small and coordinates are rounded."""

    @staticmethod
    def _transport(seen: list[httpx.Request]) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            lons = request.url.params["lon"].split("|")
            elevations = [
                {"z": IGN_NO_DATA if lon.startswith("-52.") else float(i)}
                for i, lon in enumerate(lons)
            ]
            return httpx.Response(200, json={"elevations": elevations})

        return httpx.MockTransport(handler)

    async def test_batches_fit_the_service_url_limit(self):
        # GIVEN 450 points with full float precision, one of them without data
        points = [(2.0 + i * 0.0012345678901, 48.0 + i * 0.0001) for i in range(450)]
        points[7] = (-52.414328, 4.931766)
        seen: list[httpx.Request] = []

        # WHEN the altitudes are fetched
        async with httpx.AsyncClient(transport=self._transport(seen)) as client:
            altitudes = await fetch_altitudes(points, client=client)

        # THEN the points are split in batches of IGN_BATCH_SIZE, every URL stays
        # well under 8 kB, coordinates carry 6 decimals, and the no-data point is None
        assert [len(r.url.params["lon"].split("|")) for r in seen] == [200, 200, 50]
        assert all(len(str(r.url)) < 6000 for r in seen)
        assert seen[0].url.params["lon"].split("|")[1] == "2.001235"
        assert len(altitudes) == 450
        assert altitudes[7] is None
        assert altitudes[0] == 0.0 and altitudes[449] == 49.0

    async def test_no_points_no_request(self):
        # GIVEN no point
        seen: list[httpx.Request] = []

        # WHEN the altitudes are fetched
        async with httpx.AsyncClient(transport=self._transport(seen)) as client:
            altitudes = await fetch_altitudes([], client=client)

        # THEN nothing is sent
        assert (altitudes, seen) == ([], [])


class TestFetchAltitudesPacing:
    async def test_concurrent_fetches_are_spaced_process_wide(self, monkeypatch):
        """GIVEN three fetches started at once and a 20 requests/s pace
        WHEN they run
        THEN the requests leave at least 50 ms apart, whatever the caller."""
        monkeypatch.setattr("app.services.station_meteo.IGN_REQUESTS_PER_SECOND", 20)
        instants: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            instants.append(asyncio.get_running_loop().time())
            return httpx.Response(200, json={"elevations": [{"z": 1.0}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await asyncio.gather(
                *(fetch_altitudes([(2.0, 48.0)], client=client) for _ in range(3))
            )

        gaps = [b - a for a, b in zip(instants, instants[1:], strict=False)]
        assert len(instants) == 3
        assert all(gap >= 0.045 for gap in gaps), gaps


class TestFetchAltitudesRetries:
    """A server hiccup must not fail a whole run; a client error is a bug and
    fails at once."""

    @staticmethod
    def _transport(statuses: list[int], seen: list[int]) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            status = statuses[len(seen)]
            seen.append(status)
            if status == 200:
                return httpx.Response(200, json={"elevations": [{"z": 12.0}]})
            return httpx.Response(status, text="boom")

        return httpx.MockTransport(handler)

    async def test_retries_a_server_error(self, monkeypatch):
        # GIVEN a service that answers 502 twice then 200, and no wait between tries
        monkeypatch.setattr("app.services.station_meteo.IGN_RETRY_WAIT_SECONDS", 0)
        assert IGN_RETRY_WAIT_SECONDS > 0  # the default waits, only the test does not
        seen: list[int] = []

        # WHEN one point is fetched
        async with httpx.AsyncClient(
            transport=self._transport([502, 502, 200], seen)
        ) as client:
            altitudes = await fetch_altitudes([(2.0, 48.0)], client=client)

        # THEN three requests were made and the altitude comes from the last one
        assert seen == [502, 502, 200]
        assert altitudes == [12.0]

    async def test_retries_a_rate_limit(self, monkeypatch):
        """GIVEN a service that answers 429 once then 200
        WHEN one point is fetched
        THEN the request is retried and the altitude comes from the second answer."""
        monkeypatch.setattr("app.services.station_meteo.IGN_RETRY_WAIT_SECONDS", 0)
        seen: list[int] = []

        async with httpx.AsyncClient(
            transport=self._transport([429, 200], seen)
        ) as client:
            altitudes = await fetch_altitudes([(2.0, 48.0)], client=client)

        assert seen == [429, 200]
        assert altitudes == [12.0]

    async def test_a_client_error_raises_at_once(self):
        # GIVEN a service that rejects the request (our URL is wrong)
        seen: list[int] = []

        # WHEN one point is fetched
        async with httpx.AsyncClient(transport=self._transport([414], seen)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await fetch_altitudes([(2.0, 48.0)], client=client)

        # THEN there was a single request
        assert seen == [414]
