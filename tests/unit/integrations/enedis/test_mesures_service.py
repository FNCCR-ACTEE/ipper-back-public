"""Unit tests for the Enedis SGE detailed-measures service wrapper.

The zeep ``AsyncClient`` is fully mocked: we never instantiate the real
client during unit tests, so the WSDL is not parsed and no I/O is attempted.
"""

from calendar import monthrange
from contextlib import contextmanager
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from lxml import etree
import pytest
import zeep.exceptions

from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeInvalidRequestError,
    EnedisSgeMeasureUnavailableError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.integrations.enedis.mesures_service import (
    _request_window,
    _split_windows,
    consulter_mesures_mensuelles,
    history_floor,
)


_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
_MESURES_NS = (
    "http://www.enedis.fr/sge/b2b/services/consultationmesuresdetaillees/common"
)


def _build_mesures_envelope(
    days,
    unite="Wh",
    acquittement_code="SGT200",
    acquittement_libelle="Succès",
    with_body=True,
    contexte_days=None,
):
    """Build a SOAP envelope faithful to the consulterMesuresDetailleesV3 wire.

    ``days`` is a list of dicts with optional keys ``v``, ``d``, ``n`` —
    rendered as child elements of each ``points`` node, like the real service
    does for daily ENERGIE data (no step element). ``acquittement`` is in the
    technique namespace with an unprefixed ``resultat`` child.
    """
    nsmap = {"soap": _SOAP_NS, "tech": _TECH_NS, "ns": _MESURES_NS}
    envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)
    header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
    acquittement = etree.SubElement(header, f"{{{_TECH_NS}}}acquittement")
    resultat = etree.SubElement(acquittement, "resultat")
    resultat.set("code", acquittement_code)
    resultat.text = acquittement_libelle

    body = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Body")
    if not with_body:
        return envelope

    response_el = etree.SubElement(
        body, f"{{{_MESURES_NS}}}consulterMesuresDetailleesResponseV3"
    )
    etree.SubElement(response_el, "pointId").text = "12345678901234"
    etree.SubElement(response_el, "mesuresCorrigees").text = "BRUT"

    def _add_grandeur(parent, grandeur_days):
        grandeur = etree.SubElement(parent, "grandeur")
        etree.SubElement(grandeur, "grandeurMetier").text = "CONS"
        etree.SubElement(grandeur, "grandeurPhysique").text = "EA"
        etree.SubElement(grandeur, "unite").text = unite
        for day in grandeur_days:
            point = etree.SubElement(grandeur, "points")
            for key in ("v", "d", "n"):
                if day.get(key) is not None:
                    etree.SubElement(point, key).text = day[key]

    _add_grandeur(response_el, days)
    if contexte_days is not None:
        contexte = etree.SubElement(response_el, "contexte")
        _add_grandeur(contexte, contexte_days)
    return envelope


def _month_days(annee, mois, total_wh, nature="B"):
    """One point per day of the whole month, values summing to ``total_wh``."""
    nb_days = monthrange(annee, mois)[1]
    quotient, reste = divmod(total_wh, nb_days)
    return [
        {
            "v": str(quotient + 1 if day <= reste else quotient),
            "d": f"{annee:04d}-{mois:02d}-{day:02d}",
            "n": nature,
        }
        for day in range(1, nb_days + 1)
    ]


def _twelve_months_2024():
    days = []
    for i in range(12):
        days.extend(_month_days(2024, i + 1, 350000 + i * 1000))
    return days


def _fake_settings():
    settings = MagicMock()
    settings.mock_enabled = False
    settings.login_demandeur = "test-demandeur@example.com"
    settings.login_utilisateur = "test-utilisateur@example.com"
    return settings


def _patch_client(raise_on_call=None):
    """Build a fake zeep client with an AsyncMock SOAP operation."""
    operation = AsyncMock()
    if raise_on_call is not None:
        operation.side_effect = raise_on_call
    fake_client = MagicMock()
    fake_client.service.consulterMesuresDetailleesV3 = operation
    return fake_client, operation


@contextmanager
def _patched_env(fake_client, envelope):
    with (
        patch(
            "app.integrations.enedis.mesures_service.get_enedis_sge_settings",
            return_value=_fake_settings(),
        ),
        patch(
            "app.integrations.enedis.mesures_service.get_sge_mesures_client",
            AsyncMock(return_value=fake_client),
        ),
        patch(
            "app.integrations.enedis.mesures_service.get_last_response_envelope",
            return_value=envelope,
        ),
    ):
        yield


class TestSplitWindows:
    def test_range_within_limit_is_single_window(self):
        windows = _split_windows(date(2024, 1, 1), date(2024, 12, 31))
        assert windows == [(date(2024, 1, 1), date(2024, 12, 31))]

    def test_thirteen_months_split_in_two_contiguous_windows(self):
        windows = _split_windows(date(2024, 1, 15), date(2025, 2, 15))
        assert windows == [
            (date(2024, 1, 15), date(2025, 1, 1)),
            (date(2025, 1, 1), date(2025, 2, 15)),
        ]

    def test_two_full_years_split_in_two_windows(self):
        windows = _split_windows(date(2023, 1, 1), date(2025, 1, 1))
        assert windows == [
            (date(2023, 1, 1), date(2024, 1, 1)),
            (date(2024, 1, 1), date(2025, 1, 1)),
        ]


class TestHistoryFloor:
    def test_mid_month_floors_to_next_month_start(self):
        # Boundary today - 36 months = 2023-08-10: August 2023 is truncated,
        # the first complete month within the depth is September.
        assert history_floor(date(2026, 8, 10)) == date(2023, 9, 1)

    def test_first_of_month_keeps_boundary_month(self):
        # Boundary 2023-09-01: September 2023 is entirely within the depth.
        assert history_floor(date(2026, 9, 1)) == date(2023, 9, 1)

    def test_year_boundary(self):
        assert history_floor(date(2026, 1, 15)) == date(2023, 2, 1)


class TestConsulterMesuresMensuelles:
    @pytest.mark.asyncio
    async def test_returns_12_months_success(self):
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
            )

        assert len(mesures) == 12
        operation.assert_awaited_once()
        assert [(m.annee, m.mois) for m in mesures] == [
            (2024, mois) for mois in range(1, 13)
        ]
        assert mesures[0].valeur_kwh == 350.0
        assert all(m.unite == "kWh" for m in mesures)
        assert all(m.nature == "B" for m in mesures)

    @pytest.mark.asyncio
    async def test_daily_points_aggregated_into_their_month(self):
        # ``<d>`` is the measured day itself: a full January maps to (2025, 1).
        envelope = _build_mesures_envelope(_month_days(2025, 1, 350000))
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2025, 1, 1), date(2025, 2, 1)
            )

        assert len(mesures) == 1
        mesure = mesures[0]
        assert (mesure.annee, mesure.mois) == (2025, 1)
        assert mesure.valeur_kwh == 350.0
        assert mesure.date_debut == date(2025, 1, 1)
        assert mesure.date_fin == date(2025, 2, 1)

    @pytest.mark.asyncio
    async def test_demande_payload(self):
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
            )

        demande = operation.await_args.kwargs["demande"]
        assert demande["initiateurLogin"] == "test-demandeur@example.com"
        assert demande["pointId"] == "12345678901234"
        assert demande["mesuresTypeCode"] == "ENERGIE"
        assert demande["grandeurPhysique"] == "EA"
        assert demande["dateDebut"] == date(2024, 1, 1)
        assert demande["dateFin"] == date(2024, 12, 31)
        # Production rejects any ``mesuresPas`` value for ENERGIE: the field
        # must not be sent at all.
        assert "mesuresPas" not in demande
        assert demande["mesuresCorrigees"] is False
        assert demande["sens"] == "SOUTIRAGE"
        assert demande["cadreAcces"] == "ACCORD_CLIENT"

    @pytest.mark.asyncio
    async def test_cadre_acces_parameter_forwarded(self):
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            await consulter_mesures_mensuelles(
                "12345678901234",
                date(2024, 1, 1),
                date(2024, 12, 31),
                cadre_acces="SERVICE_ACCES",
            )

        assert operation.await_args.kwargs["demande"]["cadreAcces"] == "SERVICE_ACCES"

    @pytest.mark.asyncio
    async def test_corrigees_parameter_forwarded(self):
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            await consulter_mesures_mensuelles(
                "12345678901234",
                date(2024, 1, 1),
                date(2024, 12, 31),
                corrigees=True,
            )

        assert operation.await_args.kwargs["demande"]["mesuresCorrigees"] is True

    @pytest.mark.asyncio
    async def test_window_splitting_two_calls_merged(self):
        # 24 months requested: two SGE calls, boundary month deduplicated.
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2023, 1, 1), date(2025, 1, 1)
            )

        assert operation.await_count == 2
        first = operation.await_args_list[0].kwargs["demande"]
        second = operation.await_args_list[1].kwargs["demande"]
        assert (first["dateDebut"], first["dateFin"]) == (
            date(2023, 1, 1),
            date(2024, 1, 1),
        )
        assert (second["dateDebut"], second["dateFin"]) == (
            date(2024, 1, 1),
            date(2025, 1, 1),
        )
        # The same static envelope is returned for both windows, so the merge
        # dedupes the 12 repeated months into a single occurrence each.
        assert [(m.annee, m.mois) for m in mesures] == [
            (2024, mois) for mois in range(1, 13)
        ]

    @pytest.mark.asyncio
    async def test_range_within_12_months_single_call(self):
        envelope = _build_mesures_envelope(_twelve_months_2024())
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
            )

        operation.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "expected_exception"),
        [
            ("SGT4G2", EnedisSgeConsentRefusedError),
            ("SGT4L8", EnedisSgeHistoryDepthError),
            ("SGT5O9", EnedisSgeHistoryDepthError),
            ("SGT4K4", EnedisSgeInvalidPeriodError),
            ("SGT4F6", EnedisSgePointNotFoundError),
            ("SGT4G3", EnedisSgeMeasureUnavailableError),
            ("SGT4M9", EnedisSgeMeasureUnavailableError),
            ("SGT4N8", EnedisSgeMeasureUnavailableError),
            ("SGT4Q1", EnedisSgeMeasureUnavailableError),
            ("SGT500", EnedisSgeApiError),
        ],
    )
    async def test_fault_code_mapping(self, code, expected_exception):
        envelope = _build_mesures_envelope(
            [], acquittement_code=code, acquittement_libelle="Erreur", with_body=False
        )
        fault = zeep.exceptions.Fault(message="Erreur", code="soap:Server")
        fake_client, _ = _patch_client(raise_on_call=fault)
        with _patched_env(fake_client, envelope):
            with pytest.raises(expected_exception):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_fault_without_acquittement_raises_api_error(self):
        fault = zeep.exceptions.Fault(message="Panne SGE", code="soap:Server")
        fake_client, _ = _patch_client(raise_on_call=fault)
        with _patched_env(fake_client, None):
            with pytest.raises(EnedisSgeApiError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("message", "expected_exception"),
        [
            (
                "La durée demandée n'est pas compatible avec le type de "
                "mesure demandé.",
                EnedisSgeHistoryDepthError,
            ),
            (
                "Les pas de puissances demandés sont incorrects.",
                EnedisSgeInvalidRequestError,
            ),
        ],
    )
    async def test_fault_without_sgt_code_mapped_by_libelle(
        self, message, expected_exception
    ):
        # Production raises these faults with no SGT code in the detail: the
        # mapping falls back on the fault message itself.
        fault = zeep.exceptions.Fault(message=message, code="soap:Server")
        fake_client, _ = _patch_client(raise_on_call=fault)
        with _patched_env(fake_client, None):
            with pytest.raises(expected_exception):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_functional_code_on_ok_response_raises(self):
        # No SOAP Fault, but the 200 acquittement carries a functional error.
        envelope = _build_mesures_envelope(
            [], acquittement_code="SGT4G2", with_body=False
        )
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            with pytest.raises(EnedisSgeConsentRefusedError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_timeout_raises_timeout_error(self):
        fake_client, _ = _patch_client(
            raise_on_call=httpx.TimeoutException("read timeout")
        )
        with _patched_env(fake_client, None):
            with pytest.raises(EnedisSgeTimeoutError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_transport_error_raises_api_error(self):
        fake_client, _ = _patch_client(
            raise_on_call=httpx.ConnectError("proxy unreachable")
        )
        with _patched_env(fake_client, None):
            with pytest.raises(EnedisSgeApiError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_missing_response_body_raises_api_error(self):
        envelope = _build_mesures_envelope([], with_body=False)
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            with pytest.raises(EnedisSgeApiError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

    @pytest.mark.asyncio
    async def test_nil_value_point_skipped_making_month_incomplete(self):
        # A nil ``<v>`` drops the point, so its month misses one day and is
        # dropped by the complete-month rule; the full month is kept.
        february = _month_days(2024, 2, 350000)
        march = _month_days(2024, 3, 360000)
        march[0] = {"v": None, "d": "2024-03-01", "n": "B"}
        envelope = _build_mesures_envelope(february + march)
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 4, 1)
            )

        assert [(m.annee, m.mois) for m in mesures] == [(2024, 2)]

    @pytest.mark.asyncio
    async def test_incomplete_month_dropped(self):
        # Ten days of March only: a partial sum would understate the month.
        envelope = _build_mesures_envelope(
            _month_days(2024, 2, 350000) + _month_days(2024, 3, 360000)[:10]
        )
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 4, 1)
            )

        assert [(m.annee, m.mois) for m in mesures] == [(2024, 2)]

    @pytest.mark.asyncio
    async def test_mixed_natures_aggregate_to_estime(self):
        # One estimated day suffices to mark the whole month as "E".
        february = _month_days(2024, 2, 350000)
        february[3]["n"] = "E"
        envelope = _build_mesures_envelope(february)
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 3, 1)
            )

        assert mesures[0].nature == "E"

    @pytest.mark.asyncio
    async def test_missing_nature_aggregates_to_none(self):
        # Production sends no ``<n>`` for daily ENERGIE data.
        february = [
            {"v": day["v"], "d": day["d"]} for day in _month_days(2024, 2, 350000)
        ]
        envelope = _build_mesures_envelope(february)
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 3, 1)
            )

        assert mesures[0].valeur_kwh == 350.0
        assert mesures[0].nature is None

    @pytest.mark.asyncio
    async def test_kwh_unite_passthrough(self):
        february = [
            {"v": "10", "d": day["d"], "n": "B"} for day in _month_days(2024, 2, 350000)
        ]
        envelope = _build_mesures_envelope(february, unite="kWh")
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 3, 1)
            )

        assert mesures[0].valeur_kwh == 290.0  # 29 days x 10 kWh (leap year)

    @pytest.mark.asyncio
    async def test_unexpected_unite_raises(self):
        envelope = _build_mesures_envelope(
            [{"v": "350", "d": "2024-02-01", "n": "B"}], unite="MWh"
        )
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            with pytest.raises(EnedisSgeApiError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 2, 1)
                )

    @pytest.mark.asyncio
    async def test_contexte_grandeur_ignored(self):
        # ``grandeur`` nodes nested under ``contexte`` belong to the INDEX
        # branch and must not produce measures.
        envelope = _build_mesures_envelope(
            _month_days(2024, 2, 350000),
            contexte_days=[{"v": "999999", "d": "2024-02-01", "n": "B"}],
        )
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 2, 1), date(2024, 3, 1)
            )

        assert len(mesures) == 1
        assert mesures[0].valeur_kwh == 350.0

    @pytest.mark.asyncio
    async def test_empty_points_returns_empty_list(self):
        envelope = _build_mesures_envelope([])
        fake_client, _ = _patch_client()
        with _patched_env(fake_client, envelope):
            mesures = await consulter_mesures_mensuelles(
                "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
            )

        assert mesures == []

    @pytest.mark.asyncio
    async def test_date_debut_after_date_fin_raises_without_call(self):
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, None):
            with pytest.raises(EnedisSgeInvalidPeriodError):
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 12, 31), date(2024, 1, 1)
                )

        operation.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_mock_enabled_dispatches_to_mock(self):
        settings = _fake_settings()
        settings.mock_enabled = True
        mock_fn = AsyncMock(return_value=[])
        get_client = AsyncMock()
        with (
            patch(
                "app.integrations.enedis.mesures_service.get_enedis_sge_settings",
                return_value=settings,
            ),
            patch(
                "app.integrations.enedis.mesures_service.get_sge_mesures_client",
                get_client,
            ),
            patch(
                "app.integrations.enedis.mock.mock_mesures_service."
                "mock_consulter_mesures_mensuelles",
                mock_fn,
            ),
        ):
            result = await consulter_mesures_mensuelles(
                "12345678901200", date(2024, 1, 1), date(2024, 12, 31)
            )

        assert result == []
        mock_fn.assert_awaited_once_with(
            "12345678901200",
            date(2024, 1, 1),
            date(2024, 12, 31),
            "ACCORD_CLIENT",
            False,
        )
        get_client.assert_not_awaited()


class TestRequestWindow:
    @pytest.mark.asyncio
    async def test_index_payload_never_sends_mesures_pas(self):
        """The INDEX fallback reuses the transport with its own type code."""
        envelope = _build_mesures_envelope([])
        fake_client, operation = _patch_client()
        with _patched_env(fake_client, envelope):
            await _request_window(
                fake_client,
                _fake_settings(),
                "12345678901234",
                date(2024, 1, 1),
                date(2024, 2, 1),
                "ACCORD_CLIENT",
                False,
                mesures_type_code="INDEX",
            )

        demande = operation.await_args.kwargs["demande"]
        assert demande["mesuresTypeCode"] == "INDEX"
        assert demande["grandeurPhysique"] == "EA"
        assert demande["mesuresCorrigees"] is False
        assert "mesuresPas" not in demande

    @pytest.mark.asyncio
    async def test_measure_unavailable_code_carries_the_code(self):
        envelope = _build_mesures_envelope(
            [],
            acquittement_code="SGT4G3",
            acquittement_libelle="Aucune mesure trouvée sur ce point.",
            with_body=False,
        )
        fault = zeep.exceptions.Fault(message="Erreur", code="soap:Server")
        fake_client, _ = _patch_client(raise_on_call=fault)
        with _patched_env(fake_client, envelope):
            with pytest.raises(EnedisSgeMeasureUnavailableError) as excinfo:
                await consulter_mesures_mensuelles(
                    "12345678901234", date(2024, 1, 1), date(2024, 12, 31)
                )

        assert excinfo.value.code == "SGT4G3"
        assert "Aucune mesure trouvée" in excinfo.value.message
