"""Unit tests for the Enedis SGE INDEX fallback (index_service).

Covers the INDEX response parser, the index -> monthly consumption
conversion (pure function) and the transport wrapper, without any network.
"""

from datetime import date, time, timedelta
from unittest.mock import AsyncMock, patch

from lxml import etree
import pytest

from app.enums.enedis_mesure_type import EnedisMesureTypeEnum
from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeMeasureUnavailableError,
)
from app.integrations.enedis.index_service import (
    CALENDRIER_TOTALISATEUR,
    MOTIF_DEPOSE,
    MOTIF_POSE,
    LectureIndex,
    _parse_index_envelope,
    consulter_index_lectures,
    index_vers_mesures_mensuelles,
)


_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_MESURES_NS = (
    "http://www.enedis.fr/sge/b2b/services/consultationmesuresdetaillees/common"
)

PDL = "98800001144455"


# ---------------------------------------------------------------------------
# Envelope helpers (wire shape of the homologation C2-C4 / C5 traces)
# ---------------------------------------------------------------------------


def _valeur(jour: date, v: int, iv: int | None = 0, heure: str = "01:00:00") -> dict:
    return {"d": f"{jour.isoformat()} {heure}", "v": v, "iv": iv}


def _classe(id_classe: str, valeurs: list[dict], code_cadran: str | None = None):
    return {"id": id_classe, "code_cadran": code_cadran, "valeurs": valeurs}


def _calendrier(id_calendrier: str, classes: list[dict]) -> dict:
    return {"id": id_calendrier, "classes": classes}


def _contexte(
    calendriers: list[dict] | None = None,
    *,
    releve: str = "FMR",
    type_releve: str = "RC",
    motif: str | None = None,
    physique: str = "EA",
    totalisateur: dict | None = None,
) -> dict:
    return {
        "releve": releve,
        "type": type_releve,
        "motif": motif,
        "physique": physique,
        "calendriers": calendriers or [],
        "totalisateur": totalisateur,
    }


def _build_index_envelope(
    contextes: list[dict], unite: str = "Wh", with_body: bool = True
) -> etree._Element:
    nsmap = {"soap": _SOAP_NS, "tech": _TECH_NS, "ns": _MESURES_NS}
    envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)
    header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
    acquittement = etree.SubElement(header, f"{{{_TECH_NS}}}acquittement")
    resultat = etree.SubElement(acquittement, "resultat")
    resultat.set("code", "SGT200")
    body = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Body")
    if not with_body:
        return envelope
    response = etree.SubElement(
        body, f"{{{_MESURES_NS}}}consulterMesuresDetailleesResponseV3"
    )
    etree.SubElement(response, "pointId").text = PDL

    def _add_valeurs(parent, valeurs):
        for item in valeurs:
            valeur = etree.SubElement(parent, "valeur")
            if item["d"] is not None:
                etree.SubElement(valeur, "d").text = item["d"]
            if item["v"] is not None:
                etree.SubElement(valeur, "v").text = str(item["v"])
            if item["iv"] is not None:
                etree.SubElement(valeur, "iv").text = str(item["iv"])

    for ctx in contextes:
        contexte = etree.SubElement(response, "contexte")
        etree.SubElement(contexte, "etapeMetier").text = "BRUT"
        etree.SubElement(contexte, "contexteReleve").text = ctx["releve"]
        etree.SubElement(contexte, "typeReleve").text = ctx["type"]
        if ctx["motif"]:
            etree.SubElement(contexte, "motifReleve").text = ctx["motif"]
        grandeur = etree.SubElement(contexte, "grandeur")
        etree.SubElement(grandeur, "grandeurMetier").text = "CONS"
        etree.SubElement(grandeur, "grandeurPhysique").text = ctx["physique"]
        etree.SubElement(grandeur, "unite").text = unite
        for cal in ctx["calendriers"]:
            calendrier = etree.SubElement(grandeur, "calendrier")
            etree.SubElement(calendrier, "idCalendrier").text = cal["id"]
            etree.SubElement(calendrier, "libelleCalendrier").text = cal["id"]
            for cl in cal["classes"]:
                classe = etree.SubElement(calendrier, "classeTemporelle")
                etree.SubElement(classe, "idClasseTemporelle").text = cl["id"]
                if cl["code_cadran"]:
                    etree.SubElement(classe, "codeCadran").text = cl["code_cadran"]
                _add_valeurs(classe, cl["valeurs"])
        if ctx["totalisateur"]:
            total = etree.SubElement(grandeur, "cadranTotalisateur")
            etree.SubElement(total, "codeCadran").text = ctx["totalisateur"]["code"]
            _add_valeurs(total, ctx["totalisateur"]["valeurs"])
    return envelope


# ---------------------------------------------------------------------------
# Reading helpers for the conversion tests
# ---------------------------------------------------------------------------


def _lecture(
    jour: date,
    valeur_wh: int,
    *,
    classe: str = "BASE",
    calendrier: str = "D",
    releve: str = "FMR",
    motif: str | None = None,
    iv: int = 0,
    heure: time | None = time(1, 0),
    totalisateur: bool = False,
) -> LectureIndex:
    return LectureIndex(
        jour=jour,
        heure=heure,
        valeur_wh=valeur_wh,
        iv=iv,
        calendrier=calendrier,
        classe=classe,
        contexte_releve=releve,
        type_releve="RC",
        motif_releve=motif,
        is_totalisateur=totalisateur,
    )


def _daily(start: date, end: date, wh_per_day: int = 1000, **kwargs):
    """One reading per day from ``start`` to ``end`` inclusive, the register
    growing by ``wh_per_day`` each day (index dated d = state at start of d)."""
    lectures = []
    jour = start
    while jour <= end:
        lectures.append(_lecture(jour, (jour - start).days * wh_per_day, **kwargs))
        jour += timedelta(days=1)
    return lectures


JAN = date(2025, 1, 1)
FEB = date(2025, 2, 1)
MAR = date(2025, 3, 1)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class TestParseIndexEnvelope:
    def test_parses_nested_c4_branch(self):
        envelope = _build_index_envelope(
            [
                _contexte(
                    [
                        _calendrier(
                            "D",
                            [
                                _classe(
                                    "HPH",
                                    [
                                        _valeur(date(2025, 4, 1), 83021463),
                                        _valeur(date(2025, 4, 2), 83031463),
                                    ],
                                ),
                                _classe("P", [_valeur(date(2025, 4, 1), 100)]),
                            ],
                        )
                    ]
                )
            ]
        )

        lectures = _parse_index_envelope(envelope, PDL)

        assert len(lectures) == 3
        first = lectures[0]
        assert first.jour == date(2025, 4, 1)
        assert first.heure == time(1, 0)
        assert first.valeur_wh == 83021463
        assert first.iv == 0
        assert first.calendrier == "D"
        assert first.classe == "HPH"
        assert first.contexte_releve == "FMR"
        assert first.type_releve == "RC"
        assert first.motif_releve is None
        assert first.is_totalisateur is False
        assert lectures[2].classe == "P"

    def test_totalisateur_flagged_with_its_cadran(self):
        envelope = _build_index_envelope(
            [
                _contexte(
                    [_calendrier("DI000001", [_classe("BASE", [_valeur(JAN, 10)])])],
                    releve="COL",
                    type_releve="AQ",
                    totalisateur={"code": "IDX_EAS_T", "valeurs": [_valeur(JAN, 11)]},
                )
            ]
        )

        lectures = _parse_index_envelope(envelope, PDL)

        total = [lecture for lecture in lectures if lecture.is_totalisateur]
        assert len(total) == 1
        assert total[0].calendrier == CALENDRIER_TOTALISATEUR
        assert total[0].classe == "IDX_EAS_T"
        assert total[0].valeur_wh == 11
        assert total[0].contexte_releve == "COL"

    def test_motif_releve_and_missing_iv(self):
        envelope = _build_index_envelope(
            [
                _contexte(
                    [_calendrier("D", [_classe("BASE", [_valeur(JAN, 5, iv=None)])])],
                    releve="CRI",
                    type_releve="LC",
                    motif=MOTIF_POSE,
                )
            ]
        )

        (lecture,) = _parse_index_envelope(envelope, PDL)

        assert lecture.motif_releve == MOTIF_POSE
        assert lecture.iv == 0

    def test_kwh_unit_scaled_to_wh(self):
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 12)])])])],
            unite="kWh",
        )
        (lecture,) = _parse_index_envelope(envelope, PDL)
        assert lecture.valeur_wh == 12000

    def test_unexpected_unit_raises(self):
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 12)])])])],
            unite="VArh",
        )
        with pytest.raises(EnedisSgeApiError):
            _parse_index_envelope(envelope, PDL)

    def test_non_ea_grandeur_skipped(self):
        envelope = _build_index_envelope(
            [
                _contexte(
                    [_calendrier("D", [_classe("BASE", [_valeur(JAN, 12)])])],
                    physique="ER",
                )
            ]
        )
        assert _parse_index_envelope(envelope, PDL) == []

    def test_valeur_without_d_or_v_skipped(self):
        envelope = _build_index_envelope(
            [
                _contexte(
                    [
                        _calendrier(
                            "D",
                            [
                                _classe(
                                    "BASE",
                                    [
                                        {"d": None, "v": 1, "iv": 0},
                                        {"d": "2025-01-01", "v": None, "iv": 0},
                                        {"d": "2025-01-02", "v": 3, "iv": 0},
                                    ],
                                )
                            ],
                        )
                    ]
                )
            ]
        )
        lectures = _parse_index_envelope(envelope, PDL)
        assert [(lecture.jour, lecture.heure) for lecture in lectures] == [
            (date(2025, 1, 2), None)
        ]

    def test_no_contexte_is_empty_not_error(self):
        assert _parse_index_envelope(_build_index_envelope([]), PDL) == []

    def test_missing_body_raises(self):
        with pytest.raises(EnedisSgeApiError):
            _parse_index_envelope(_build_index_envelope([], with_body=False), PDL)


# ---------------------------------------------------------------------------
# Conversion index -> monthly consumption
# ---------------------------------------------------------------------------


class TestIndexVersMensuel:
    def test_daily_readings_give_exact_month_nature_b(self):
        mesures = index_vers_mesures_mensuelles(_daily(JAN, FEB), JAN, FEB, PDL)

        assert len(mesures) == 1
        mesure = mesures[0]
        assert (mesure.annee, mesure.mois) == (2025, 1)
        assert mesure.valeur_kwh == 31.0
        assert mesure.nature == "B"
        assert mesure.unite == "kWh"
        assert mesure.source == EnedisMesureTypeEnum.index.value
        assert (mesure.date_debut, mesure.date_fin) == (JAN, FEB)

    def test_monthly_readings_mid_month_are_prorated_and_estimated(self):
        """Readings on the 15th: 1000 Wh/day on both sides, January gets
        14 days from the Dec->Jan interval and 17 from Jan->Feb."""
        lectures = [
            _lecture(date(2024, 12, 15), 0),
            _lecture(date(2025, 1, 15), 31_000),
            _lecture(date(2025, 2, 15), 62_000),
        ]

        mesures = index_vers_mesures_mensuelles(lectures, date(2024, 12, 1), MAR, PDL)

        assert [(m.annee, m.mois, m.valeur_kwh, m.nature) for m in mesures] == [
            (2025, 1, 31.0, "E")
        ]

    def test_uneven_prorata_value(self):
        """Dec 20 -> Jan 10 (21 days, 4200 Wh): January's share is 9 days."""
        lectures = [
            _lecture(date(2024, 12, 20), 0),
            _lecture(date(2025, 1, 10), 4_200),
        ] + _daily(date(2025, 1, 10), FEB, 100)[0:]
        # Re-base the daily tail on the Jan 10 index (4200 Wh).
        lectures = lectures[:2] + [
            _lecture(lecture.jour, lecture.valeur_wh + 4_200)
            for lecture in _daily(date(2025, 1, 10), FEB, 100)[1:]
        ]

        (mesure,) = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)

        assert mesure.valeur_kwh == pytest.approx(1.8 + 2.2)  # 9*200 + 22*100 Wh
        assert mesure.nature == "E"

    def test_month_without_closing_index_is_dropped(self):
        lectures = _daily(JAN, date(2025, 1, 31))
        assert index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL) == []

    def test_readings_of_the_aligned_first_only_keep_nature_b(self):
        lectures = [_lecture(JAN, 0), _lecture(FEB, 31_000), _lecture(MAR, 59_000)]

        mesures = index_vers_mesures_mensuelles(lectures, JAN, MAR, PDL)

        assert [(m.mois, m.valeur_kwh, m.nature) for m in mesures] == [
            (1, 31.0, "B"),
            (2, 28.0, "B"),
        ]

    def test_gap_inside_month_keeps_exact_total(self):
        """A missing daily reading is covered by the longer interval."""
        lectures = [lecture for lecture in _daily(JAN, FEB) if lecture.jour.day != 10]

        (mesure,) = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)

        assert (mesure.valeur_kwh, mesure.nature) == (31.0, "B")

    def test_decreasing_index_drops_the_month(self):
        lectures = _daily(JAN, FEB)
        lectures[10] = _lecture(lectures[10].jour, 500)  # rollover on Jan 11
        assert index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL) == []

    def test_depose_without_pose_hides_the_regular_reading_of_that_day(self):
        """Old register read at 01:00 then removed at 14:00, new register
        first read the day after: the two registers are never differenced,
        even when the new index is above the old one."""
        swap = date(2025, 1, 15)
        lectures = [
            *_daily(JAN, swap),
            _lecture(swap, 14_500, motif=MOTIF_DEPOSE, heure=time(14, 0)),
            *[
                _lecture(lecture.jour, lecture.valeur_wh + 100_000)
                for lecture in _daily(swap + timedelta(days=1), FEB)
            ],
        ]

        assert index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL) == []

    @pytest.mark.parametrize("iv", [1, 2, 4])
    def test_invalid_iv_reading_is_ignored(self, iv):
        """The flagged reading is skipped; the interval around it still
        covers its day, so the month stays complete."""
        lectures = _daily(JAN, FEB)
        lectures[5] = _lecture(lectures[5].jour, 999_999, iv=iv)

        (mesure,) = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)

        assert (mesure.valeur_kwh, mesure.nature) == (31.0, "B")

    def test_iv_bit_8_is_kept(self):
        lectures = _daily(JAN, FEB)
        lectures[5] = _lecture(lectures[5].jour, lectures[5].valeur_wh, iv=8)
        (mesure,) = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)
        assert mesure.valeur_kwh == 31.0

    def test_flagged_closing_index_drops_the_month(self):
        lectures = _daily(JAN, FEB)
        lectures[-1] = _lecture(FEB, 31_000, iv=1)
        assert index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL) == []

    def test_meter_change_with_depose_and_pose_keeps_the_month(self):
        """DEPOSE closes the old register on the change day, POSE opens the
        new one at 0: every day stays covered, no consumption is lost."""
        before = _daily(JAN, date(2025, 1, 9))  # Jan 1..9, 0..8000
        change = [
            _lecture(date(2025, 1, 10), 9_000, releve="CRI", motif=MOTIF_DEPOSE),
            _lecture(date(2025, 1, 10), 0, releve="CRI", motif=MOTIF_POSE),
        ]
        after = [
            _lecture(date(2025, 1, 10) + timedelta(days=n), n * 1000)
            for n in range(1, 23)  # Jan 11..Feb 1, 1000..22000
        ]

        (mesure,) = index_vers_mesures_mensuelles(
            before + change + after, JAN, FEB, PDL
        )

        assert (mesure.valeur_kwh, mesure.nature) == (31.0, "B")

    def test_pose_without_depose_leaves_a_gap(self):
        """No closing reading of the old register: the day before the POSE
        cannot be measured, the month is dropped."""
        before = _daily(JAN, date(2025, 1, 9))
        change = [_lecture(date(2025, 1, 10), 0, releve="CRI", motif=MOTIF_POSE)]
        after = [
            _lecture(date(2025, 1, 10) + timedelta(days=n), n * 1000)
            for n in range(1, 23)
        ]
        assert (
            index_vers_mesures_mensuelles(before + change + after, JAN, FEB, PDL) == []
        )

    def test_regular_flow_beats_on_demand_reading_same_day(self):
        lectures = _daily(JAN, FEB) + [
            _lecture(date(2025, 1, 5), 999_999, releve="CRD", heure=time(0, 0))
        ]
        (mesure,) = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)
        assert (mesure.valeur_kwh, mesure.nature) == (31.0, "B")

    def test_classes_are_summed_and_incomplete_reading_ignored(self):
        hp = _daily(JAN, FEB, 600, classe="HP")
        hc = [
            lecture
            for lecture in _daily(JAN, FEB, 400, classe="HC")
            if lecture.jour.day != 5  # HC missing on Jan 5 -> reading unusable
        ]

        (mesure,) = index_vers_mesures_mensuelles(hp + hc, JAN, FEB, PDL)

        assert (mesure.valeur_kwh, mesure.nature) == (31.0, "B")

    def test_two_calendars_are_not_summed(self):
        distributeur = _daily(JAN, FEB, 1000, calendrier="D")
        fournisseur = _daily(
            JAN, FEB, 600, calendrier="FC000032", classe="HP"
        ) + _daily(JAN, FEB, 400, calendrier="FC000032", classe="HC")

        (mesure,) = index_vers_mesures_mensuelles(
            distributeur + fournisseur, JAN, FEB, PDL
        )

        assert mesure.valeur_kwh == 31.0

    def test_totalisateur_preferred_over_calendars(self):
        base = _daily(JAN, FEB, 1000, calendrier="DI000001")
        total = _daily(
            JAN,
            FEB,
            900,
            calendrier=CALENDRIER_TOTALISATEUR,
            classe="IDX_EAS_T",
            totalisateur=True,
        )

        (mesure,) = index_vers_mesures_mensuelles(base + total, JAN, FEB, PDL)

        assert mesure.valeur_kwh == 27.9

    def test_months_outside_window_not_emitted(self):
        lectures = _daily(date(2024, 12, 1), MAR)
        mesures = index_vers_mesures_mensuelles(lectures, JAN, FEB, PDL)
        assert [(m.annee, m.mois) for m in mesures] == [(2025, 1)]

    def test_rounding_to_wh(self):
        (mesure,) = index_vers_mesures_mensuelles(_daily(JAN, FEB, 1), JAN, FEB, PDL)
        assert mesure.valeur_kwh == 0.031

    def test_single_reading_yields_nothing(self):
        assert index_vers_mesures_mensuelles([_lecture(JAN, 0)], JAN, FEB, PDL) == []

    def test_empty(self):
        assert index_vers_mesures_mensuelles([], JAN, FEB, PDL) == []


# ---------------------------------------------------------------------------
# Transport wrapper
# ---------------------------------------------------------------------------


def _fake_settings(mock_enabled: bool = False):
    return type(
        "FakeSettings",
        (),
        {"mock_enabled": mock_enabled, "login_demandeur": "login@test"},
    )()


class TestConsulterIndexLectures:
    @pytest.mark.asyncio
    async def test_requests_index_one_day_past_the_window(self):
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 1)])])])]
        )
        request = AsyncMock(return_value=envelope)
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client",
                AsyncMock(return_value=object()),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
        ):
            lectures = await consulter_index_lectures(
                PDL, JAN, FEB, today=date(2025, 6, 1)
            )

        request.assert_awaited_once()
        args, kwargs = request.await_args
        assert args[2:7] == (PDL, JAN, date(2025, 2, 2), "ACCORD_CLIENT", False)
        assert kwargs == {"mesures_type_code": "INDEX"}
        assert len(lectures) == 1

    @pytest.mark.asyncio
    async def test_end_capped_at_today_and_windows_merged(self):
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 1)])])])]
        )
        request = AsyncMock(return_value=envelope)
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client",
                AsyncMock(return_value=object()),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
        ):
            lectures = await consulter_index_lectures(
                PDL, date(2024, 1, 1), date(2025, 3, 1), today=date(2025, 2, 10)
            )

        # 13 months + cap -> two windows; the same reading returned twice
        # is deduplicated.
        assert request.await_count == 2
        assert request.await_args_list[-1].args[4] == date(2025, 2, 10)
        assert len(lectures) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("date_fin", "expected_ends"),
        [
            (date(2025, 1, 1), [date(2025, 1, 2)]),
            (
                date(2027, 1, 1),
                [date(2025, 1, 1), date(2026, 1, 1), date(2027, 1, 2)],
            ),
        ],
    )
    async def test_trailing_day_is_absorbed_by_the_last_window(
        self, date_fin, expected_ends
    ):
        """A 12-month chunk is one SGE call, not 12 months + a 1-day window."""
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 1)])])])]
        )
        request = AsyncMock(return_value=envelope)
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client",
                AsyncMock(return_value=object()),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
        ):
            await consulter_index_lectures(
                PDL, date(2024, 1, 1), date_fin, today=date(2027, 6, 1)
            )

        assert [call.args[4] for call in request.await_args_list] == expected_ends
        assert request.await_args_list[0].args[3] == date(2024, 1, 1)

    @pytest.mark.asyncio
    async def test_window_without_measure_keeps_the_other_windows(self):
        """Point commissioned inside the range: the oldest window answers
        SGT4G3, the readings of the newer one are still returned."""
        envelope = _build_index_envelope(
            [_contexte([_calendrier("D", [_classe("BASE", [_valeur(JAN, 1)])])])]
        )
        request = AsyncMock(
            side_effect=[
                EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune mesure trouvée"),
                envelope,
            ]
        )
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client",
                AsyncMock(return_value=object()),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
        ):
            lectures = await consulter_index_lectures(
                PDL, date(2023, 1, 1), date(2025, 1, 1), today=date(2025, 6, 1)
            )

        assert request.await_count == 2
        assert len(lectures) == 1

    @pytest.mark.asyncio
    async def test_no_measure_on_every_window_raises(self):
        request = AsyncMock(
            side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune mesure")
        )
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client",
                AsyncMock(return_value=object()),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
            pytest.raises(EnedisSgeMeasureUnavailableError) as excinfo,
        ):
            await consulter_index_lectures(
                PDL, date(2023, 1, 1), date(2025, 1, 1), today=date(2025, 6, 1)
            )

        assert request.await_count == 2
        assert excinfo.value.code == "SGT4G3"

    @pytest.mark.asyncio
    async def test_window_entirely_in_the_future_makes_no_call(self):
        request = AsyncMock()
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch("app.integrations.enedis.index_service._request_window", request),
        ):
            assert (
                await consulter_index_lectures(PDL, FEB, MAR, today=date(2025, 1, 15))
                == []
            )
        request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_period(self):
        with pytest.raises(EnedisSgeInvalidPeriodError):
            await consulter_index_lectures(PDL, FEB, JAN)

    @pytest.mark.asyncio
    async def test_mock_enabled_dispatches_to_mock(self):
        mock = AsyncMock(return_value=[])
        with (
            patch(
                "app.integrations.enedis.index_service.get_enedis_sge_settings",
                return_value=_fake_settings(mock_enabled=True),
            ),
            patch(
                "app.integrations.enedis.mock.mock_mesures_service.mock_consulter_index_lectures",
                mock,
            ),
            patch(
                "app.integrations.enedis.index_service.get_sge_mesures_client"
            ) as get_client,
        ):
            await consulter_index_lectures(PDL, JAN, FEB)

        mock.assert_awaited_once_with(PDL, JAN, FEB, "ACCORD_CLIENT")
        get_client.assert_not_called()
