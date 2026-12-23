"""Unit tests for the Enedis SGE detailed-measures mock service.

Validates that the mock produces envelopes identical to what the real zeep
client would return (fed through the production parser), and that all
scenarios behave correctly.
"""

from datetime import date
import json
from unittest.mock import AsyncMock, patch

import pytest

from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgeMeasureUnavailableError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.integrations.enedis.client import get_last_response_envelope
from app.integrations.enedis.index_service import (
    CALENDRIER_TOTALISATEUR,
    index_vers_mesures_mensuelles,
)
from app.integrations.enedis.mesures_service import consulter_mesures_mensuelles
from app.integrations.enedis.mock.mock_mesures_service import (
    _SEASONAL_FACTORS,
    INCOMPLETE_MISSING_DAYS,
    PARTIAL_MONTH_DAYS,
    _generate_days,
    _pdl_factor,
    mock_consulter_index_lectures,
    mock_consulter_mesures_mensuelles,
)
from app.integrations.enedis.mock.mock_sge_service import reset_fixtures_cache


_FIXTURES = {
    "mesures_default_scenario": "success",
    "mesures_pdls": {
        "00": {"scenario": "success", "data": {"base_wh": 350000}},
        "11": {
            "scenario": "success",
            "data": {"base_wh": 350000, "incomplete_month_indices": [0]},
        },
        "66": {
            "scenario": "partial_estime",
            "data": {"base_wh": 350000, "estimated_month_indices": [9, 10, 11]},
        },
        "99": {
            "scenario": "success",
            "data": {
                "base_wh": 350000,
                "missing_month_indices": [2],
                "partial_month_indices": [5],
            },
        },
        "77": {"scenario": "consent_refused"},
        "88": {"scenario": "history_depth"},
        "33": {"scenario": "point_inconnu"},
        "44": {"scenario": "timeout"},
        "55": {"scenario": "bogus_scenario"},
        "12": {
            "scenario": "index_fallback",
            "data": {"base_wh": 350000, "index_profile": "daily_fmr"},
        },
        "13": {
            "scenario": "index_fallback",
            "data": {
                "base_wh": 350000,
                "index_profile": "monthly_rm",
                "reading_day": 15,
            },
        },
        "14": {
            "scenario": "index_fallback",
            "data": {
                "base_wh": 350000,
                "index_profile": "daily_fmr",
                "reset_date": "2024-03-10",
            },
        },
        "21": {
            "scenario": "index_fallback",
            "data": {
                "base_wh": 350000,
                "energie_behaviour": "empty",
                "index_profile": "daily_fmr",
            },
        },
        "24": {
            "scenario": "index_fallback",
            "data": {"base_wh": 350000, "index_profile": "totalisateur_c5"},
        },
    },
}


@pytest.fixture(autouse=True)
def _mock_settings(tmp_path):
    fixtures_path = tmp_path / "fixtures.json"
    fixtures_path.write_text(json.dumps(_FIXTURES), encoding="utf-8")

    mock_settings = type(
        "FakeSettings",
        (),
        {
            "mock_enabled": True,
            "mock_fixtures_path": str(fixtures_path),
        },
    )()
    with (
        patch(
            "app.integrations.enedis.mock.mock_sge_service.get_enedis_sge_settings",
            return_value=mock_settings,
        ),
        patch(
            "app.integrations.enedis.mesures_service.get_enedis_sge_settings",
            return_value=mock_settings,
        ),
    ):
        reset_fixtures_cache()
        yield
    reset_fixtures_cache()


def _expected_kwh(pdl_identifier: str, base_wh: int, month: int) -> float:
    """Mirror of the mock's monthly total formula, in kWh."""
    return int(base_wh * _SEASONAL_FACTORS[month] * _pdl_factor(pdl_identifier)) / 1000


class TestMockConsulterMesuresSuccess:
    async def test_returns_one_measure_per_month(self):
        mesures = await mock_consulter_mesures_mensuelles(
            "12345678901200", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
        )
        assert len(mesures) == 12
        assert [(m.annee, m.mois) for m in mesures] == [
            (2024, mois) for mois in range(1, 13)
        ]
        assert all(m.unite == "kWh" for m in mesures)
        assert all(m.nature == "B" for m in mesures)
        # Deterministic seasonal profile scaled per PDL from base_wh=350000.
        assert mesures[0].valeur_kwh == _expected_kwh("12345678901200", 350000, 1)
        assert mesures[6].valeur_kwh == _expected_kwh("12345678901200", 350000, 7)
        # Winter (January) consumes more than summer (July).
        assert mesures[0].valeur_kwh > mesures[6].valeur_kwh

    async def test_distinct_pdls_get_distinct_curves(self):
        # Same "00" success scenario, different identifiers → different scale.
        mesures_a = await mock_consulter_mesures_mensuelles(
            "12345678901200", date(2024, 1, 1), date(2024, 6, 30), "ACCORD_CLIENT"
        )
        mesures_b = await mock_consulter_mesures_mensuelles(
            "99999999999900", date(2024, 1, 1), date(2024, 6, 30), "ACCORD_CLIENT"
        )
        assert [m.valeur_kwh for m in mesures_a] != [m.valeur_kwh for m in mesures_b]

    async def test_sets_parseable_response_envelope(self):
        await mock_consulter_mesures_mensuelles(
            "12345678901200", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
        )
        envelope = get_last_response_envelope()
        assert envelope is not None
        assert envelope.find(".//{*}consulterMesuresDetailleesResponseV3") is not None


class TestMockConsulterMesuresPartialEstime:
    async def test_marks_configured_months_estimated(self):
        mesures = await mock_consulter_mesures_mensuelles(
            "12345678901266", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
        )
        assert len(mesures) == 12
        assert [m.nature for m in mesures[:9]] == ["B"] * 9
        assert [m.nature for m in mesures[9:]] == ["E"] * 3


class TestMockConsulterMesuresGaps:
    async def test_missing_and_partial_months_are_absent(self):
        """A missing month yields no point; a partial month goes through the
        production complete-month rule and is dropped as well."""
        mesures = await mock_consulter_mesures_mensuelles(
            "12345678901299", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
        )
        assert [(m.annee, m.mois) for m in mesures] == [
            (2024, mois) for mois in range(1, 13) if mois not in (3, 6)
        ]
        # The remaining months keep the regular dense profile.
        assert mesures[0].valeur_kwh == _expected_kwh("12345678901299", 350000, 1)

    async def test_partial_month_emits_only_the_first_days(self):
        envelope_days = _generate_days(
            "12345678901299",
            date(2024, 1, 1),
            date(2024, 7, 1),
            {"missing_month_indices": [2], "partial_month_indices": [5]},
        )
        by_month = {}
        for day in envelope_days:
            by_month.setdefault(day["d"][:7], 0)
            by_month[day["d"][:7]] += 1
        assert "2024-03" not in by_month
        assert by_month["2024-06"] == PARTIAL_MONTH_DAYS
        assert by_month["2024-01"] == 31


class TestMockConsulterMesuresIncomplete:
    async def test_incomplete_month_is_dropped_by_aggregation(self):
        """The first requested month misses its last days: the production
        complete-month rule drops it, the following months stay dense."""
        mesures = await mock_consulter_mesures_mensuelles(
            "12345678901211", date(2024, 1, 1), date(2024, 4, 1), "ACCORD_CLIENT"
        )
        assert [(m.annee, m.mois) for m in mesures] == [(2024, 2), (2024, 3)]
        assert mesures[0].valeur_kwh == _expected_kwh("12345678901211", 350000, 2)

    async def test_incomplete_month_withholds_the_last_days(self):
        envelope_days = _generate_days(
            "12345678901211",
            date(2024, 1, 1),
            date(2024, 3, 1),
            {"incomplete_month_indices": [0]},
        )
        january = sorted(day["d"] for day in envelope_days if day["d"] < "2024-02")
        assert len(january) == 31 - INCOMPLETE_MISSING_DAYS
        assert january[-1] == date(2024, 1, 31 - INCOMPLETE_MISSING_DAYS).isoformat()
        assert sum(day["d"] >= "2024-02" for day in envelope_days) == 29


class TestMockConsulterMesuresErrors:
    async def test_consent_refused_raises(self):
        with pytest.raises(EnedisSgeConsentRefusedError):
            await mock_consulter_mesures_mensuelles(
                "12345678901277", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
            )

    async def test_history_depth_raises(self):
        with pytest.raises(EnedisSgeHistoryDepthError):
            await mock_consulter_mesures_mensuelles(
                "12345678901288", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
            )

    async def test_point_inconnu_raises(self):
        with pytest.raises(EnedisSgePointNotFoundError):
            await mock_consulter_mesures_mensuelles(
                "12345678901233", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
            )

    async def test_timeout_raises(self):
        with pytest.raises(EnedisSgeTimeoutError):
            await mock_consulter_mesures_mensuelles(
                "12345678901244", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
            )

    async def test_unknown_scenario_raises_api_error(self):
        with pytest.raises(EnedisSgeApiError):
            await mock_consulter_mesures_mensuelles(
                "12345678901255", date(2024, 1, 1), date(2024, 12, 31), "ACCORD_CLIENT"
            )


class TestMockConsulterMesuresDefaultScenario:
    async def test_unlisted_pdl_uses_default_success(self):
        mesures = await mock_consulter_mesures_mensuelles(
            "99999999999998", date(2024, 1, 1), date(2024, 6, 30), "ACCORD_CLIENT"
        )
        assert [(m.annee, m.mois) for m in mesures] == [
            (2024, mois) for mois in range(1, 7)
        ]


class TestNoNetworkWhenMockEnabled:
    async def test_public_function_never_builds_client(self):
        # Acceptance criterion: with ENEDIS_SGE_MOCK_ENABLED=true the public
        # wrapper must not open any network client.
        get_client = AsyncMock(side_effect=AssertionError("network client built"))
        with patch(
            "app.integrations.enedis.mesures_service.get_sge_mesures_client",
            get_client,
        ):
            mesures = await consulter_mesures_mensuelles(
                "12345678901200", date(2024, 1, 1), date(2024, 12, 31)
            )

        assert len(mesures) == 12
        get_client.assert_not_awaited()


class TestMockIndexFallback:
    """INDEX branch of the mock: ENERGIE unavailable, index readings fed
    through the production parser and conversion."""

    DEBUT = date(2024, 1, 1)
    FIN = date(2024, 7, 1)

    async def _index_months(self, pdl: str):
        lectures = await mock_consulter_index_lectures(
            pdl, self.DEBUT, self.FIN, "ACCORD_CLIENT"
        )
        return lectures, index_vers_mesures_mensuelles(
            lectures, self.DEBUT, self.FIN, pdl
        )

    @pytest.mark.asyncio
    async def test_energie_raises_measure_unavailable(self):
        with pytest.raises(EnedisSgeMeasureUnavailableError) as excinfo:
            await mock_consulter_mesures_mensuelles(
                "12345678901212", self.DEBUT, self.FIN, "ACCORD_CLIENT"
            )
        assert excinfo.value.code == "SGT4G3"

    @pytest.mark.asyncio
    async def test_energie_empty_behaviour(self):
        mesures = await mock_consulter_mesures_mensuelles(
            "12345678901221", self.DEBUT, self.FIN, "ACCORD_CLIENT"
        )
        assert mesures == []

    @pytest.mark.asyncio
    async def test_non_index_pdl_has_no_readings(self):
        assert (
            await mock_consulter_index_lectures(
                "12345678901200", self.DEBUT, self.FIN, "ACCORD_CLIENT"
            )
            == []
        )

    @pytest.mark.asyncio
    async def test_daily_c4_matches_energie_months_of_same_profile(self):
        """Parity: the register accumulates the ENERGIE daily values, so the
        INDEX months equal what a ``success`` PDL with the same factor gets."""
        pdl = "12345678901212"
        lectures, mesures = await self._index_months(pdl)

        assert {lecture.classe for lecture in lectures} == {
            "HPH",
            "P",
            "HCH",
            "HPE",
            "HCE",
        }
        assert all(lecture.contexte_releve == "FMR" for lecture in lectures)
        assert lectures[0].jour == self.DEBUT
        assert lectures[-1].jour == self.FIN  # closing index included
        assert [(m.mois, m.nature, m.source) for m in mesures] == [
            (mois, "B", "index") for mois in range(1, 7)
        ]
        # Same daily values as the ENERGIE mock -> same monthly totals.
        expected = [
            int(350000 * _SEASONAL_FACTORS[mois] * _pdl_factor(pdl)) / 1000
            for mois in range(1, 7)
        ]
        assert [m.valeur_kwh for m in mesures] == pytest.approx(expected)

    @pytest.mark.asyncio
    async def test_monthly_readings_are_prorated(self):
        pdl = "12345678901213"
        lectures, mesures = await self._index_months(pdl)

        assert all(lecture.jour.day == 15 for lecture in lectures)
        assert all(lecture.type_releve == "RM" for lecture in lectures)
        # Dec 15 is outside the window: January cannot be closed, Feb..May can
        # (June needs the July 15 reading, absent).
        assert [(m.mois, m.nature) for m in mesures] == [
            (mois, "E") for mois in range(2, 6)
        ]

    @pytest.mark.asyncio
    async def test_meter_change_keeps_every_month(self):
        pdl = "12345678901214"
        lectures, mesures = await self._index_months(pdl)

        motifs = {lecture.motif_releve for lecture in lectures}
        assert {"DEPOSE_FOURNISSEUR", "POSE_FOURNISSEUR"} <= motifs
        assert [m.mois for m in mesures] == list(range(1, 7))
        expected = [
            int(350000 * _SEASONAL_FACTORS[mois] * _pdl_factor(pdl)) / 1000
            for mois in range(1, 7)
        ]
        assert [m.valeur_kwh for m in mesures] == pytest.approx(expected)

    @pytest.mark.asyncio
    async def test_c5_totalisateur_is_not_double_counted(self):
        pdl = "12345678901224"
        lectures, mesures = await self._index_months(pdl)

        assert {lecture.calendrier for lecture in lectures} == {
            "DI000001",
            "FC000032",
            CALENDRIER_TOTALISATEUR,
        }
        expected = [
            int(350000 * _SEASONAL_FACTORS[mois] * _pdl_factor(pdl)) / 1000
            for mois in range(1, 7)
        ]
        assert [m.valeur_kwh for m in mesures] == pytest.approx(expected)

    @pytest.mark.asyncio
    async def test_envelope_is_captured_for_diagnostics(self):
        await mock_consulter_index_lectures(
            "12345678901212", self.DEBUT, date(2024, 2, 1), "ACCORD_CLIENT"
        )
        envelope = get_last_response_envelope()
        assert envelope.find(".//contexte/contexteReleve").text == "FMR"
        assert envelope.find(".//contexte/grandeur/calendrier/idCalendrier").text == "D"
