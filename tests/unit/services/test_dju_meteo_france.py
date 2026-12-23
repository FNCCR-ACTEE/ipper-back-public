"""Unit tests for the Météo-France open-data reader."""

from datetime import UTC, datetime
import gzip
import json

import httpx
import pytest

from app.services.dju_meteo_france import (
    DATASET_URL,
    DailyScan,
    file_code,
    list_files,
    monthly_rows,
    monthly_values,
    parse_file,
    scan_file,
)


HEADER = "NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJ;RR;QRR;TN;QTN;TX;QTX;TM"


def _csv(rows: list[tuple[str, str, str, str, str]]) -> bytes:
    """Gzipped file with the real column layout (extra columns ignored)."""
    lines = [HEADER]
    for numero, nom, day, tn, tx in rows:
        lines.append(f"{numero};{nom};45.9;5.3;250;{day};0.0;1;{tn};1;{tx};1;")
    return gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))


class TestParseFile:
    def test_latest_and_previous_files_are_recognised(self):
        """GIVEN the rolling file names of the dataset
        WHEN they are parsed
        THEN code, kind and window come out, and other resources are ignored."""
        latest = parse_file(
            "https://x/BASE/QUOT/Q_2A_latest-2025-2026_RR-T-Vent.csv.gz"
        )
        previous = parse_file(
            "https://x/BASE/QUOT/Q_985_previous-1950-2024_RR-T-Vent.csv.gz"
        )
        assert (latest.code, latest.kind, latest.start, latest.end) == (
            "2A",
            "latest",
            2025,
            2026,
        )
        assert latest.label == "latest-2025-2026"
        assert previous.label == "previous-1950-2024"
        assert (
            parse_file(
                "https://x/BASE/QUOT/Q_01_latest-2025-2026_autres-parametres.csv.gz"
            )
            is None
        )

    def test_file_code_of_a_station(self):
        """GIVEN metropolitan, Corsican and overseas station numbers
        WHEN their file code is derived
        THEN two characters apply, three overseas, Corsica is 20."""
        assert file_code("01089001") == "01"
        assert file_code("20004002") == "20"
        assert file_code("98508001") == "985"


class TestMonthlyValues:
    def test_days_are_summed_by_month_and_completeness_checked(self):
        """GIVEN a complete January and two days of February
        WHEN the monthly rows are built
        THEN January is complete, February is not, both rounded to one decimal."""
        daily = {f"202601{d:02d}": (2.0, 10.0) for d in range(1, 32)}
        daily["20260201"] = (14.0, 24.0)
        daily["20260202"] = (22.0, 34.0)

        rows = monthly_rows(
            "01089001", daily, "latest-2025-2026", {2026}, datetime.now(UTC)
        )

        janvier, fevrier = rows
        assert (janvier["annee"], janvier["mois"], janvier["est_complet"]) == (
            2026,
            1,
            True,
        )
        assert janvier["djch"] == pytest.approx(31 * 12.0)
        assert janvier["nombre_jours"] == 31
        assert fevrier["est_complet"] is False
        assert fevrier["djfr"] == pytest.approx(6 * (0.08 + 0.42 * 0.6) + 10.0, abs=0.1)
        assert fevrier["source_fichier"] == "latest-2025-2026"

    def test_years_outside_the_request_are_dropped(self):
        """GIVEN days of 2024 and 2025
        WHEN only 2025 is requested
        THEN 2024 produces no row."""
        daily = {"20241215": (0.0, 5.0), "20250115": (0.0, 5.0)}
        rows = monthly_rows("x", daily, "previous-1950-2024", {2025}, datetime.now(UTC))
        assert [r["annee"] for r in rows] == [2025]

    def test_monthly_values_count_measured_days(self):
        assert monthly_values({"20250101": (0.0, 10.0)})[(2025, 1)][2] == 1


class TestScanFile:
    async def test_only_wanted_stations_since_first_day_are_kept(self):
        """GIVEN a gzipped file with two stations and an old row
        WHEN it is scanned for one station from 2025
        THEN only that station's recent days are kept, and its last day recorded."""
        content = _csv(
            [
                ("01089001", "AMBERIEU", "20241231", "1.0", "9.0"),
                ("01089001", "AMBERIEU", "20250101", "2.0", "10.0"),
                ("01089001", "AMBERIEU", "20250102", "", "10.0"),
                ("01014002", "ARBENT", "20250101", "-9.4", "13.2"),
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=content)

        scan = DailyScan()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await scan_file(
                client, "https://x/Q_01_latest.csv.gz", {"01089001"}, "20250101", scan
            )

        assert scan.daily == {"01089001": {"20250101": (2.0, 10.0)}}
        assert scan.last_day == {"01089001": "20250102"}


class TestListFiles:
    async def test_files_of_the_wanted_codes_only(self):
        """GIVEN the dataset resources
        WHEN the files of the Ain are listed
        THEN only its RR-T-Vent files come back."""
        resources = {
            "resources": [
                {"url": "https://x/Q_01_latest-2025-2026_RR-T-Vent.csv.gz"},
                {"url": "https://x/Q_01_previous-1950-2024_RR-T-Vent.csv.gz"},
                {"url": "https://x/Q_02_latest-2025-2026_RR-T-Vent.csv.gz"},
                {"url": "https://x/Q_01_latest-2025-2026_autres-parametres.csv.gz"},
            ]
        }

        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == DATASET_URL
            return httpx.Response(200, content=json.dumps(resources).encode())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            files = await list_files(client, {"01"})

        assert sorted(f.label for f in files) == [
            "latest-2025-2026",
            "previous-1950-2024",
        ]
