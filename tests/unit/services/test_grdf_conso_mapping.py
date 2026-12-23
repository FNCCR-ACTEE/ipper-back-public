"""Unit tests of the monthly aggregation of the GRDF consumption streams.

The JDD cases replay the bodies of the ADICT mock (``fixtures.json``), which
are GRDF's own sandbox answers: 1M ``09999999900617``, 6M ``09999999975102``,
JJ ``GI999055``, MM ``GI999947``.
"""

from datetime import date, timedelta
import json
from pathlib import Path

import pytest

from app.integrations.grdf.model import ReleveConso
from app.services.consommation_pdl import ReleveAPI
from app.services.grdf_conso_mapping import releves_to_mensuel


FIXTURES = (
    Path(__file__).parents[3] / "app/integrations/grdf/mock/fixtures.json"
).read_text(encoding="utf-8")


def _jdd(family: str, scenario: str) -> list[ReleveConso]:
    """Data blocks of a mock scenario, as the client returns them (blocks
    carrying a ``statut_restitution`` are dropped by the client)."""
    lines = json.loads(FIXTURES)[family]["scenarios"][scenario]["ndjson"]
    return [
        ReleveConso.model_validate(line)
        for line in lines
        if not line.get("statut_restitution")
    ]


def _publiee(
    debut: date,
    fin: date,
    energie: float,
    *,
    qualif: str = "Mesuré",
    statut: str = "Définitive",
) -> ReleveConso:
    return ReleveConso.model_validate(
        {
            "pce": {"id_pce": "09999999900617"},
            "consommation": {
                "date_debut_consommation": f"{debut.isoformat()}T06:00:00+01:00",
                "date_fin_consommation": f"{fin.isoformat()}T06:00:00+01:00",
                "energie": energie,
                "type_qualif_conso": qualif,
                "statut_conso": statut,
            },
        }
    )


def _informative(
    jour: date, energie: float, *, qualif: str = "Mesuré", statut: str = "Définitive"
) -> ReleveConso:
    releve = _publiee(
        jour, jour + timedelta(days=1), energie, qualif=qualif, statut=statut
    )
    releve.consommation.journee_gaziere = jour
    return releve


def _mois_informatif(annee: int, mois: int, nb_jours: int, **kwargs):
    return [
        _informative(date(annee, mois, jour), 10, **kwargs)
        for jour in range(1, nb_jours + 1)
    ]


def _as_tuples(releves: list[ReleveAPI]) -> list[tuple]:
    return [(r.annee, r.mois, round(r.valeur, 2), r.nature) for r in releves]


class TestJdd:
    def test_1m_published_blocks_yield_the_only_complete_month(self):
        """Blocks run from one reading to the next: August starts on the 2nd
        and October stops on the 12th, only September is complete."""
        releves = releves_to_mensuel([], _jdd("consos_publiees", "success_1M"), "1M")

        assert _as_tuples(releves) == [(2021, 9, 45.0, "B")]

    def test_6m_blocks_are_spread_over_their_months(self):
        releves = releves_to_mensuel([], _jdd("consos_publiees", "success_6M"), "6M")

        mois = [(r.annee, r.mois) for r in releves]
        assert mois[0] == (2021, 9)
        assert mois[-1] == (2022, 7)
        assert len(mois) == 11
        # 56 812 kWh over the 184 days from 2021-08-03 to 2022-02-03.
        septembre = releves[0]
        assert septembre.valeur == pytest.approx(56812 / 184 * 30)
        assert septembre.nature == "B"
        # February 2022 mixes the measured block and the estimated one.
        fevrier = next(r for r in releves if (r.annee, r.mois) == (2022, 2))
        assert fevrier.nature == "E"

    def test_jj_blocks_without_a_complete_month_yield_nothing(self):
        assert releves_to_mensuel([], _jdd("consos_publiees", "success_JJ"), "JJ") == []

    def test_mm_month_is_completed_by_the_next_block(self):
        releves = releves_to_mensuel([], _jdd("consos_publiees", "success_MM"), "MM")

        (janvier,) = releves
        assert (janvier.annee, janvier.mois, janvier.nature) == (2023, 1, "B")
        # 01-01..01-27 in full, plus 5 of the 31 days of the next block.
        assert janvier.valeur == pytest.approx(37877 + 42167 / 31 * 5)

    @pytest.mark.parametrize(
        ("scenario", "frequence"), [("success_1M", "1M"), ("success_MM", "MM")]
    )
    def test_partial_informative_months_yield_nothing(self, scenario, frequence):
        informatives = _jdd("consos_informatives", scenario)

        assert releves_to_mensuel(informatives, [], frequence) == []


class TestInformatives:
    def test_full_month_is_summed(self):
        releves = releves_to_mensuel(_mois_informatif(2024, 2, 29), [], "1M")

        assert _as_tuples(releves) == [(2024, 2, 290.0, "B")]

    def test_month_missing_a_day_is_not_emitted(self):
        assert releves_to_mensuel(_mois_informatif(2024, 2, 28), [], "1M") == []

    def test_one_estimated_day_makes_the_month_estimated(self):
        jours = _mois_informatif(2024, 4, 29)
        jours.append(_informative(date(2024, 4, 30), 10, qualif="Estimé"))

        (releve,) = releves_to_mensuel(jours, [], "MM")

        assert releve.nature == "E"

    def test_absence_de_donnees_leaves_the_day_uncovered(self):
        jours = _mois_informatif(2024, 4, 29)
        jours.append(_informative(date(2024, 4, 30), 0, qualif="Absence de Données"))

        assert releves_to_mensuel(jours, [], "1M") == []

    def test_ignored_for_a_frequency_without_informative_data(self):
        assert releves_to_mensuel(_mois_informatif(2024, 2, 29), [], "6M") == []

    def test_considered_when_the_frequency_is_unknown(self):
        assert len(releves_to_mensuel(_mois_informatif(2024, 2, 29), [], None)) == 1


class TestPubliees:
    def test_block_straddling_two_months_is_prorated(self):
        publiees = [
            _publiee(date(2024, 3, 1), date(2024, 3, 16), 150),
            _publiee(date(2024, 3, 16), date(2024, 4, 15), 300),
            _publiee(date(2024, 4, 15), date(2024, 5, 1), 160),
        ]

        releves = releves_to_mensuel([], publiees, "1M")

        # March: 150 + 16 of the 30 days of the second block.
        # April: 14 remaining days of the second block + 160.
        assert _as_tuples(releves) == [(2024, 3, 310.0, "B"), (2024, 4, 300.0, "B")]

    def test_definitive_block_covering_exactly_the_month_wins(self):
        """Over the informative days and over any prorata."""
        informatives = _mois_informatif(2024, 6, 30)
        publiees = [_publiee(date(2024, 6, 1), date(2024, 7, 1), 999, qualif="Estimé")]

        releves = releves_to_mensuel(informatives, publiees, "1M")

        assert _as_tuples(releves) == [(2024, 6, 999.0, "E")]

    def test_provisional_exact_block_does_not_win_over_informatives(self):
        informatives = _mois_informatif(2024, 6, 30)
        publiees = [
            _publiee(date(2024, 6, 1), date(2024, 7, 1), 999, statut="Provisoire")
        ]

        releves = releves_to_mensuel(informatives, publiees, "1M")

        assert _as_tuples(releves) == [(2024, 6, 300.0, "B")]

    def test_definitive_block_overrides_a_provisional_one_on_the_same_days(self):
        publiees = [
            _publiee(date(2024, 6, 1), date(2024, 7, 1), 600),
            _publiee(date(2024, 6, 1), date(2024, 7, 1), 300, statut="Provisoire"),
        ]

        releves = releves_to_mensuel([], publiees, "6M")

        assert _as_tuples(releves) == [(2024, 6, 600.0, "B")]

    def test_empty_and_dataless_blocks_are_ignored(self):
        publiees = [
            _publiee(
                date(2024, 6, 1), date(2024, 6, 1), 0, qualif="Absence de Données"
            ),
            ReleveConso.model_validate({"pce": {"id_pce": "09999999900617"}}),
        ]

        assert releves_to_mensuel([], publiees, "1M") == []


def test_replay_is_deterministic_whatever_the_order():
    publiees = _jdd("consos_publiees", "success_6M")

    first = releves_to_mensuel([], publiees, "6M")
    replay = releves_to_mensuel([], list(reversed(publiees)) + publiees, "6M")

    assert _as_tuples(first) == _as_tuples(replay)
