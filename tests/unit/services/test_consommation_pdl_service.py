"""Unit tests for consommation_pdl service."""

from collections import namedtuple
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.constants.energie import UNIT_TO_KWH_RATE
from app.enums.agregation_annuelle_statut import ConsommationAgregationStatutEnum
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.saisie_masse import ConsommationCorrectionActionEnum
from app.exceptions.consommation_pdl import ConsommationPDLMoisInvalideError
from app.exceptions.pdl import PDLNotFoundError, PDLNotNetworkError
from app.schemas.consommation_pdl import (
    ConsommationPDLResponse,
    ConsommationPDLUpdate,
)
from app.services import (
    ajustement_climatique as ajustement_service,
    consommation_pdl as consommation_pdl_module,
)
from app.services.ajustement_climatique import FacteurIndex
from app.services.consommation_pdl import (
    NETWORK_PDL_CLASSES,
    ReleveAPI,
    _dernier_mois_attendu,
    _is_api_retained,
    _is_conflict_row,
    _keep_releve,
    _motif_reason,
    _normalize_api_nature,
    _switch_to_manual_correction,
    agreger_par_annee,
    compute_consommation_effective,
    compute_consommation_statut,
    get_agregations_annuelles,
    get_agregations_annuelles_by_site,
    get_consommation_pdl_kpi,
    get_consommations_pdl_mensuelles_by_site,
    get_pdl_for_consommation,
    proratiser_mois,
    resolve_correction_action,
    to_response,
    validate_mois_saisie,
    validate_pdl_is_network,
)


@pytest.fixture(autouse=True)
def _sans_ajustement_climatique(monkeypatch):
    """GIVEN views tested with a mocked database, the climatic factors are
    neutralised: the adjustment has its own tests."""
    absent = FacteurIndex({}, None, AjustementAbsenceEnum.site_sans_station)

    async def _facteurs(db, _id):
        return absent

    monkeypatch.setattr(ajustement_service, "facteurs_du_site", _facteurs)
    monkeypatch.setattr(ajustement_service, "facteurs_du_pdl", _facteurs)
    monkeypatch.setattr(
        consommation_pdl_module,
        "queue_pdl_sites_climat_refresh",
        AsyncMock(return_value=0),
    )


class TestGetConsommationEffective:
    """Tests for the manual/API priority rule (compute_consommation_effective)."""

    @staticmethod
    def _make_row(consommation, consommation_api, source_retenue=None):
        row = MagicMock()
        row.consommation = consommation
        row.consommation_api = consommation_api
        row.source_retenue = source_retenue
        return row

    def test_manual_only(self):
        """Manual-only row returns the manual value."""
        assert compute_consommation_effective(self._make_row(1200.0, None)) == 1200.0

    def test_api_only(self):
        """API-only row falls back to the API value."""
        assert compute_consommation_effective(self._make_row(None, 1300.0)) == 1300.0

    def test_both_without_selection_manual_wins(self):
        """Without an explicit selection, the manual value takes precedence."""
        assert compute_consommation_effective(self._make_row(1200.0, 1300.0)) == 1200.0

    def test_source_api_selected(self):
        """Selecting 'api' returns the API value even if a manual one exists."""
        assert (
            compute_consommation_effective(self._make_row(1200.0, 1300.0, "api"))
            == 1300.0
        )

    def test_source_manuelle_selected(self):
        """Selecting 'manuelle' returns the manual value."""
        assert (
            compute_consommation_effective(self._make_row(1200.0, 1300.0, "manuelle"))
            == 1200.0
        )

    def test_value_less_row_returns_none(self):
        """A row without any value has no effective consumption (defensive:
        the DB constraint forbids such a row)."""
        assert compute_consommation_effective(self._make_row(None, None)) is None


class TestIsConflictRow:
    """Tests for the Python mirror of the conflict SQL predicate."""

    @staticmethod
    def _make_row(consommation, consommation_api, source_retenue=None):
        row = MagicMock()
        row.consommation = consommation
        row.consommation_api = consommation_api
        row.source_retenue = source_retenue
        return row

    def test_diverging_values_without_selection_is_conflict(self):
        assert _is_conflict_row(self._make_row(100.0, 120.0)) is True

    def test_equal_values_after_rounding_is_not_conflict(self):
        assert _is_conflict_row(self._make_row(100.0, 100.004)) is False

    def test_selected_source_resolves_conflict(self):
        assert _is_conflict_row(self._make_row(100.0, 120.0, "api")) is False

    def test_single_value_is_not_conflict(self):
        assert _is_conflict_row(self._make_row(100.0, None)) is False
        assert _is_conflict_row(self._make_row(None, 120.0)) is False


class TestComputeConsommationStatut:
    """Tests for the Python mirror of ConsommationPDLResponse.statut."""

    @staticmethod
    def _make_row(consommation, consommation_api, source_retenue=None):
        row = MagicMock()
        row.consommation = consommation
        row.consommation_api = consommation_api
        row.source_retenue = source_retenue
        return row

    @staticmethod
    def _schema_statut(consommation, consommation_api, source_retenue):
        now = datetime.now(UTC)
        return ConsommationPDLResponse.model_validate(
            {
                "id": uuid4(),
                "pdl_id": uuid4(),
                "annee": 2025,
                "mois": 1,
                "consommation": consommation,
                "consommation_api": consommation_api,
                "source_retenue": source_retenue,
                "created_at": now,
                "updated_at": now,
            }
        ).statut

    @pytest.mark.parametrize(
        ("consommation", "consommation_api", "source_retenue", "expected"),
        [
            (1200.0, None, None, ConsommationStatutEnum.manuelle),
            (None, 1300.0, None, ConsommationStatutEnum.api),
            (1200.0, 1300.0, None, ConsommationStatutEnum.conflit),
            (1200.0, 1200.0, None, ConsommationStatutEnum.manuelle),
            (1200.0, 1300.0, "api", ConsommationStatutEnum.api),
            (1200.0, 1300.0, "manuelle", ConsommationStatutEnum.correction_manuelle),
        ],
        ids=[
            "manual_only",
            "api_only",
            "conflict",
            "equal_values_no_selection",
            "source_api",
            "source_manuelle_over_api",
        ],
    )
    def test_statut_matches_schema(
        self, consommation, consommation_api, source_retenue, expected
    ):
        """The service mirror yields the schema's statut for every case."""
        row = self._make_row(consommation, consommation_api, source_retenue)

        assert compute_consommation_statut(row) == expected
        assert compute_consommation_statut(row) == self._schema_statut(
            consommation, consommation_api, source_retenue
        )


_PDLRow = namedtuple(
    "_PDLRow",
    "id pdl_identifier type_energie energy_class unit taux source",
    defaults=("utilisateur",),
)


class TestGetConsommationsPdlMensuellesBySite:
    """Tests for get_consommations_pdl_mensuelles_by_site (Python assembly)."""

    @staticmethod
    def _make_conso(pdl_id, annee, mois, consommation=100.0, consommation_api=None):
        row = MagicMock()
        row.periodicite = "mensuelle"
        row.pdl_id = pdl_id
        row.annee = annee
        row.mois = mois
        row.consommation = consommation
        row.consommation_api = consommation_api
        row.source_retenue = None
        return row

    @staticmethod
    def _mock_db(pdl_rows, conso_rows):
        pdl_result = MagicMock()
        pdl_result.all.return_value = list(pdl_rows)
        conso_result = MagicMock()
        conso_result.scalars.return_value = list(conso_rows)
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=[pdl_result, conso_result])
        return db

    @staticmethod
    def _pdl_row(pdl_id, taux, identifier="PRM1"):
        return _PDLRow(
            pdl_id,
            identifier,
            EnergyTypeEnum.electricite,
            PDLClassEnum.electricite,
            "kwh",
            taux,
        )

    @pytest.mark.asyncio
    async def test_no_pdl_returns_empty_without_second_query(self):
        db = self._mock_db([], [])

        assert await get_consommations_pdl_mensuelles_by_site(db, uuid4()) == []
        assert db.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_quantities_are_prorated_and_rounded(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 70.0)],
            [
                self._make_conso(pdl_id, 2025, 1, consommation=1234.56),
                self._make_conso(
                    pdl_id, 2025, 2, consommation=None, consommation_api=1250.0
                ),
            ],
        )

        items = await get_consommations_pdl_mensuelles_by_site(db, uuid4())

        assert len(items) == 1
        item = items[0]
        assert item.pdl_id == pdl_id
        assert item.pdl_identifier == "PRM1"
        assert item.type_energie == EnergyTypeEnum.electricite
        assert item.unit == "kwh"
        assert item.taux_affectation == 70.0
        assert [
            (m.annee, m.mois, m.quantite, m.statut) for m in item.consommations
        ] == [
            (2025, 1, 864.19, ConsommationStatutEnum.manuelle),
            (2025, 2, 875.0, ConsommationStatutEnum.api),
        ]

    @pytest.mark.asyncio
    async def test_float_rate_sum_is_rounded(self):
        """A batiments-mode sum such as 33.33 + 33.33 is exposed as 66.66."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 33.33 + 33.33)],
            [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)],
        )

        items = await get_consommations_pdl_mensuelles_by_site(db, uuid4())

        assert items[0].taux_affectation == 66.66
        assert items[0].consommations[0].quantite == 666.6

    @pytest.mark.asyncio
    async def test_rate_zero_keeps_pdl_with_zero_quantities(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 0.0)],
            [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)],
        )

        items = await get_consommations_pdl_mensuelles_by_site(db, uuid4())

        assert items[0].taux_affectation == 0.0
        assert items[0].consommations[0].quantite == 0.0

    @pytest.mark.asyncio
    async def test_pdl_without_rows_has_empty_consommations(self):
        with_rows = uuid4()
        without_rows = uuid4()
        db = self._mock_db(
            [
                self._pdl_row(with_rows, 100.0, "PRM1"),
                self._pdl_row(without_rows, 100.0, "PRM2"),
            ],
            [self._make_conso(with_rows, 2025, 1)],
        )

        items = await get_consommations_pdl_mensuelles_by_site(db, uuid4())

        assert [(i.pdl_identifier, len(i.consommations)) for i in items] == [
            ("PRM1", 1),
            ("PRM2", 0),
        ]

    @pytest.mark.asyncio
    async def test_value_less_row_is_skipped(self):
        """A row without any value (forbidden in DB) is ignored defensively."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 100.0)],
            [self._make_conso(pdl_id, 2025, 1, consommation=None)],
        )

        items = await get_consommations_pdl_mensuelles_by_site(db, uuid4())

        assert items[0].consommations == []


class TestGetAgregationsAnnuellesBySite:
    """Tests for get_agregations_annuelles_by_site (Python assembly)."""

    _make_conso = staticmethod(TestGetConsommationsPdlMensuellesBySite._make_conso)
    _mock_db = staticmethod(TestGetConsommationsPdlMensuellesBySite._mock_db)
    _pdl_row = staticmethod(TestGetConsommationsPdlMensuellesBySite._pdl_row)

    @pytest.mark.asyncio
    async def test_no_pdl_returns_empty_without_second_query(self):
        db = self._mock_db([], [])

        assert await get_agregations_annuelles_by_site(db, uuid4()) == []
        assert db.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_yearly_totals_are_prorated_and_rounded_once(self):
        """The year total is summed then prorated, rounded once to 2 decimals."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 70.0)],
            [
                self._make_conso(pdl_id, 2024, m, consommation=100.0)
                for m in range(1, 12)
            ]
            + [
                self._make_conso(
                    pdl_id, 2024, 12, consommation=None, consommation_api=134.56
                )
            ],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        assert len(items) == 1
        item = items[0]
        assert item.pdl_id == pdl_id
        assert item.pdl_identifier == "PRM1"
        assert item.type_energie == EnergyTypeEnum.electricite
        assert item.unit == "kwh"
        assert item.taux_affectation == 70.0
        by_year = {a.annee: a for a in item.agregations}
        assert sorted(by_year) == [2021, 2022, 2023, 2024, 2025, 2026]
        assert by_year[2024].quantite == 864.19  # (1100 + 134.56) × 0.7
        assert by_year[2024].statut == ConsommationAgregationStatutEnum.renseignee
        assert by_year[2024].mois_manquants == []

    @pytest.mark.asyncio
    async def test_statuses_and_months_ignore_the_rate(self):
        """A PDL at 0 % keeps its real statuses with zero quantities."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 0.0)],
            [
                self._make_conso(pdl_id, 2024, 1, consommation=100.0),
                self._make_conso(
                    pdl_id, 2024, 2, consommation=100.0, consommation_api=130.0
                ),
            ],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        year = {a.annee: a for a in items[0].agregations}[2024]
        assert items[0].taux_affectation == 0.0
        assert year.quantite == 0.0
        assert year.statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert year.mois_manquants == list(range(3, 13))
        assert year.mois_en_conflit == [2]

    @pytest.mark.asyncio
    async def test_pdl_without_rows_exposes_whole_window_as_missing(self):
        with_rows = uuid4()
        without_rows = uuid4()
        db = self._mock_db(
            [
                self._pdl_row(with_rows, 100.0, "PRM1"),
                self._pdl_row(without_rows, 100.0, "PRM2"),
            ],
            [self._make_conso(with_rows, 2025, 1)],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        assert [i.pdl_identifier for i in items] == ["PRM1", "PRM2"]
        empty = items[1].agregations
        assert [a.annee for a in empty] == [2021, 2022, 2023, 2024, 2025, 2026]
        assert {a.statut for a in empty} == {
            ConsommationAgregationStatutEnum.donnee_manquante
        }
        assert {a.quantite for a in empty} == {0.0}

    @pytest.mark.asyncio
    async def test_matches_pdl_level_aggregation_at_full_rate(self):
        """At 100 % the site view is the PDL-level aggregation, unchanged."""
        pdl_id = uuid4()
        rows = [
            self._make_conso(pdl_id, 2024, m, consommation=10.005) for m in range(1, 13)
        ]
        today = date(2026, 6, 12)

        site_items = await get_agregations_annuelles_by_site(
            self._mock_db([self._pdl_row(pdl_id, 100.0)], rows), uuid4(), today=today
        )
        pdl_result = MagicMock()
        pdl_result.scalars.return_value.all.return_value = rows
        # Second query of the PDL-level view: the PDL itself (energy, unit and
        # source for the kWh rate), the same electricity PDL as the site row.
        pdl_result.scalar_one_or_none.return_value = SimpleNamespace(
            type_energie="electricite", unit="kwh", source="utilisateur"
        )
        pdl_db = AsyncMock()
        pdl_db.execute = AsyncMock(return_value=pdl_result)
        pdl_items = await get_agregations_annuelles(pdl_db, pdl_id, today=today)

        assert site_items[0].agregations == pdl_items


class TestDernierMoisAttendu:
    """Tests for the expected-month window used by annual aggregations."""

    def test_past_year_expects_all_months(self):
        assert _dernier_mois_attendu(2024, date(2026, 6, 12)) == 12

    def test_current_year_stops_at_previous_month(self):
        assert _dernier_mois_attendu(2026, date(2026, 6, 12)) == 5

    def test_january_current_year_has_no_expected_month(self):
        assert _dernier_mois_attendu(2026, date(2026, 1, 15)) == 0

    def test_future_year_expects_all_months(self):
        assert _dernier_mois_attendu(2027, date(2026, 6, 12)) == 12


class TestGetAgregationsAnnuelles:
    """Tests for get_agregations_annuelles function."""

    @staticmethod
    def _make_row(
        annee,
        mois,
        consommation=100.0,
        consommation_api=None,
        source_retenue=None,
    ):
        row = MagicMock()
        row.annee = annee
        row.mois = mois
        row.consommation = consommation
        row.consommation_api = consommation_api
        row.source_retenue = source_retenue
        return row

    @staticmethod
    def _mock_db(rows):
        result = MagicMock()
        result.scalars.return_value.all.return_value = list(rows)
        db = AsyncMock()
        db.execute = AsyncMock(return_value=result)
        return db

    @staticmethod
    def _by_year(aggregations):
        return {a.annee: a for a in aggregations}

    @pytest.mark.asyncio
    async def test_no_rows_returns_empty_years_from_2021(self):
        """A PDL without any row still exposes every year from 2021 to the
        current year, all 'donnee_manquante' with every expected month
        missing."""
        aggregations = await get_agregations_annuelles(
            self._mock_db([]), uuid4(), today=date(2026, 6, 12)
        )

        assert [a.annee for a in aggregations] == [2021, 2022, 2023, 2024, 2025, 2026]
        for aggregation in aggregations:
            assert aggregation.quantite == 0.0
            assert (
                aggregation.statut == ConsommationAgregationStatutEnum.donnee_manquante
            )
            assert aggregation.mois_en_conflit == []
        by_year = self._by_year(aggregations)
        for annee in range(2021, 2026):
            assert by_year[annee].mois_manquants == list(range(1, 13))
        # Current year: only the elapsed months (up to May) are expected.
        assert by_year[2026].mois_manquants == [1, 2, 3, 4, 5]

    @pytest.mark.asyncio
    async def test_years_before_first_row_are_included_from_2021(self):
        """Years between 2021 and the first recorded row are represented as
        'donnee_manquante' with every month missing."""
        rows = [self._make_row(2024, mois, consommation=100.0) for mois in range(1, 13)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        assert [(a.annee, a.statut) for a in aggregations] == [
            (2021, ConsommationAgregationStatutEnum.donnee_manquante),
            (2022, ConsommationAgregationStatutEnum.donnee_manquante),
            (2023, ConsommationAgregationStatutEnum.donnee_manquante),
            (2024, ConsommationAgregationStatutEnum.renseignee),
            (2025, ConsommationAgregationStatutEnum.donnee_manquante),
            (2026, ConsommationAgregationStatutEnum.donnee_manquante),
        ]
        by_year = self._by_year(aggregations)
        for annee in (2021, 2022, 2023):
            assert by_year[annee].quantite == 0.0
            assert by_year[annee].mois_manquants == list(range(1, 13))
        assert by_year[2024].quantite == 1200.0

    @pytest.mark.asyncio
    async def test_rows_before_2021_extend_the_range(self):
        """2021 is a floor, not a filter: a row recorded earlier makes the
        series start on its year."""
        rows = [self._make_row(2020, mois, consommation=50.0) for mois in range(1, 13)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        assert [a.annee for a in aggregations] == list(range(2020, 2027))
        by_year = self._by_year(aggregations)
        assert by_year[2020].statut == ConsommationAgregationStatutEnum.renseignee
        assert by_year[2020].quantite == 600.0

    @pytest.mark.asyncio
    async def test_complete_past_year_and_complete_current_year(self):
        """Past years are 'renseignee'; the current year is 'annee_en_cours'
        when every elapsed month holds a resolved value."""
        rows = [self._make_row(2025, mois, consommation=100.0) for mois in range(1, 13)]
        rows += [self._make_row(2026, mois, consommation=200.0) for mois in range(1, 6)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        by_year = self._by_year(aggregations)
        assert by_year[2025].statut == ConsommationAgregationStatutEnum.renseignee
        assert by_year[2026].statut == ConsommationAgregationStatutEnum.annee_en_cours
        assert by_year[2025].quantite == 1200.0
        assert by_year[2026].quantite == 1000.0
        for annee in (2025, 2026):
            assert by_year[annee].mois_manquants == []
            assert by_year[annee].mois_en_conflit == []

    @pytest.mark.asyncio
    async def test_missing_month_wins_over_conflict(self):
        """A year with both a missing month and a conflict is
        'donnee_manquante' (priority over conflit), and both month lists
        are exposed."""
        rows = [
            # January is missing on purpose.
            self._make_row(2026, 2, consommation=100.0, consommation_api=120.0),
            self._make_row(2026, 3, consommation=100.0),
            self._make_row(2026, 4, consommation=100.0),
            self._make_row(2026, 5, consommation=100.0),
        ]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2026]
        assert aggregation.statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert aggregation.mois_manquants == [1]
        assert aggregation.mois_en_conflit == [2]

    @pytest.mark.asyncio
    async def test_conflict_when_no_month_is_missing(self):
        """An unresolved conflict marks the year as 'conflit', while the
        manual value still contributes to the quantity."""
        rows = [self._make_row(2026, mois, consommation=100.0) for mois in range(1, 6)]
        rows[1].consommation_api = 120.0

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2026]
        assert aggregation.statut == ConsommationAgregationStatutEnum.conflit
        assert aggregation.quantite == 500.0
        assert aggregation.mois_manquants == []
        assert aggregation.mois_en_conflit == [2]

    @pytest.mark.asyncio
    async def test_conflict_months_are_exposed_sorted(self):
        """Conflict months are exposed as 1-12 integers sorted ascending,
        whatever the row order."""
        rows = [
            self._make_row(2025, 4, consommation=100.0, consommation_api=120.0),
            self._make_row(2025, 12, consommation=100.0),
            self._make_row(2025, 2, consommation=100.0, consommation_api=140.0),
            self._make_row(2025, 1, consommation=100.0),
            self._make_row(2025, 3, consommation=100.0, consommation_api=110.0),
        ]
        rows += [
            self._make_row(2025, mois, consommation=100.0) for mois in range(5, 12)
        ]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2025]
        assert aggregation.statut == ConsommationAgregationStatutEnum.conflit
        assert aggregation.mois_en_conflit == [2, 3, 4]
        assert aggregation.mois_manquants == []

    @pytest.mark.asyncio
    async def test_arbitrated_conflict_uses_selected_value(self):
        """A resolved conflict contributes the selected source value."""
        rows = [
            self._make_row(
                2026,
                mois,
                consommation=100.0,
                consommation_api=150.0,
                source_retenue="api",
            )
            for mois in range(1, 6)
        ]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2026]
        assert aggregation.statut == ConsommationAgregationStatutEnum.annee_en_cours
        assert aggregation.quantite == 750.0
        assert aggregation.mois_manquants == []
        # The conflict was arbitrated: no month is listed as conflicting.
        assert aggregation.mois_en_conflit == []

    @pytest.mark.asyncio
    async def test_value_less_row_counts_as_missing(self):
        """A row without any value is a missing data point (defensive: the
        DB constraint forbids such a row)."""
        rows = [self._make_row(2026, mois, consommation=100.0) for mois in range(1, 5)]
        rows.append(self._make_row(2026, 5, consommation=None))

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2026]
        assert aggregation.statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert aggregation.mois_manquants == [5]
        assert aggregation.mois_en_conflit == []

    @pytest.mark.asyncio
    async def test_missing_year_between_recorded_years_is_included(self):
        """Years without any row inside the range are still represented."""
        rows = [self._make_row(2024, 12, consommation=100.0)]
        rows += [self._make_row(2026, mois, consommation=100.0) for mois in range(1, 6)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        by_year = self._by_year(aggregations)
        assert by_year[2024].statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert by_year[2025].statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert by_year[2026].statut == ConsommationAgregationStatutEnum.annee_en_cours
        assert by_year[2024].mois_manquants == list(range(1, 12))
        assert by_year[2025].mois_manquants == list(range(1, 13))
        assert by_year[2026].mois_manquants == []


class TestMotifReason:
    """Tests for the audit reason derived from the arbitration motif."""

    def test_no_motif_yields_no_reason(self):
        """A PATCH without arbitration produces no audit reason."""
        assert _motif_reason(ConsommationPDLUpdate(consommation=1200.0)) is None

    def test_standard_motif_uses_its_label(self):
        """A standard motif is logged with its human-readable label."""
        data = ConsommationPDLUpdate(source_retenue="api", motif="erreur_compteur")
        assert _motif_reason(data) == "Erreur compteur"

    def test_motif_autre_appends_the_precision(self):
        """The 'autre' motif is logged with its free-text precision."""
        data = ConsommationPDLUpdate(
            source_retenue="api",
            motif="autre",
            motif_precision="Relevé contesté",
        )
        assert _motif_reason(data) == "Autre : Relevé contesté"


class TestIsApiRetained:
    """Tests for the 'retained source is the telemetered one' predicate."""

    @pytest.mark.parametrize(
        ("source_retenue", "expected"),
        [("api", True), ("manuelle", False), (None, False)],
    )
    def test_only_an_api_selection_counts(self, source_retenue, expected):
        row = MagicMock()
        row.source_retenue = source_retenue
        assert _is_api_retained(row) is expected


class TestSwitchToManualCorrection:
    """Tests for the automatic flip of an 'api' row to a manual correction."""

    def test_flips_source_and_clears_previous_arbitration(self):
        row = MagicMock()
        row.source_retenue = "api"
        row.motif = "telereleve_selectionne"
        row.motif_precision = "detail"
        user = MagicMock()
        user.id = uuid4()
        user.prenom = "Ada"
        user.nom = "Lovelace"
        user.email = "ada@example.org"

        _switch_to_manual_correction(row, user)

        assert row.source_retenue == "manuelle"
        assert row.motif is None
        assert row.motif_precision is None
        assert row.selection_user_id == user.id
        assert row.selection_user_name == "Ada Lovelace"
        assert row.selection_at is not None


class TestNetworkPdlClasses:
    """Tests for NETWORK_PDL_CLASSES constant."""

    def test_contains_electricite(self):
        """Electricite should be in network PDL classes."""
        assert PDLClassEnum.electricite in NETWORK_PDL_CLASSES

    def test_contains_gaz_naturel(self):
        """Gaz naturel should be in network PDL classes."""
        assert PDLClassEnum.gaz_naturel in NETWORK_PDL_CLASSES

    def test_contains_rcu_rfu(self):
        """RCU/RFU should be in network PDL classes."""
        assert PDLClassEnum.rcu_rfu in NETWORK_PDL_CLASSES

    def test_does_not_contain_hors_reseau(self):
        """Hors reseau should NOT be in network PDL classes."""
        assert PDLClassEnum.hors_reseau not in NETWORK_PDL_CLASSES

    def test_exactly_three_classes(self):
        """Should have exactly 3 network PDL classes."""
        assert len(NETWORK_PDL_CLASSES) == 3


class TestValidatePdlIsNetwork:
    """Tests for validate_pdl_is_network function."""

    def test_electricite_is_valid(self):
        """Electricite PDL should be valid."""
        pdl = MagicMock()
        pdl.id = uuid4()
        pdl.energy_class = PDLClassEnum.electricite

        # Should not raise
        validate_pdl_is_network(pdl)

    def test_gaz_naturel_is_valid(self):
        """Gaz naturel PDL should be valid."""
        pdl = MagicMock()
        pdl.id = uuid4()
        pdl.energy_class = PDLClassEnum.gaz_naturel

        # Should not raise
        validate_pdl_is_network(pdl)

    def test_rcu_rfu_is_valid(self):
        """RCU/RFU PDL should be valid."""
        pdl = MagicMock()
        pdl.id = uuid4()
        pdl.energy_class = PDLClassEnum.rcu_rfu

        # Should not raise
        validate_pdl_is_network(pdl)

    def test_hors_reseau_raises_error(self):
        """Hors reseau PDL should raise PDLNotNetworkError."""
        pdl = MagicMock()
        pdl.id = uuid4()
        pdl.energy_class = PDLClassEnum.hors_reseau

        with pytest.raises(PDLNotNetworkError) as exc_info:
            validate_pdl_is_network(pdl)

        assert exc_info.value.pdl_id == pdl.id
        assert exc_info.value.energy_class == "hors_reseau"


class TestValidateMoisSaisie:
    """Tests for validate_mois_saisie function (entry limited to previous month)."""

    def test_previous_month_is_valid(self):
        """The month preceding today is the latest allowed entry."""
        # Should not raise
        validate_mois_saisie(2026, 5, today=date(2026, 6, 12))

    def test_older_month_is_valid(self):
        """Any month before the previous one is allowed."""
        validate_mois_saisie(2025, 12, today=date(2026, 6, 12))
        validate_mois_saisie(2020, 1, today=date(2026, 6, 12))

    def test_current_month_raises_error(self):
        """The current month is rejected with the exact business message."""
        with pytest.raises(ConsommationPDLMoisInvalideError) as exc_info:
            validate_mois_saisie(2026, 6, today=date(2026, 6, 12))

        assert exc_info.value.message == (
            "Mois invalide : la saisie est limitée au mois précédent (mai 2026)."
        )
        assert exc_info.value.status_code == 422

    def test_future_month_raises_error(self):
        """A month after the current one is rejected."""
        with pytest.raises(ConsommationPDLMoisInvalideError):
            validate_mois_saisie(2026, 7, today=date(2026, 6, 12))

    def test_future_year_raises_error(self):
        """Any month of a future year is rejected."""
        with pytest.raises(ConsommationPDLMoisInvalideError):
            validate_mois_saisie(2027, 1, today=date(2026, 6, 12))

    def test_january_boundary_allows_december_of_previous_year(self):
        """In January, the latest allowed month is December of the previous year."""
        # Should not raise
        validate_mois_saisie(2025, 12, today=date(2026, 1, 10))

    def test_january_boundary_rejects_january(self):
        """In January, the current month is rejected with December in the message."""
        with pytest.raises(ConsommationPDLMoisInvalideError) as exc_info:
            validate_mois_saisie(2026, 1, today=date(2026, 1, 10))

        assert exc_info.value.message == (
            "Mois invalide : la saisie est limitée au mois précédent (décembre 2025)."
        )


class TestGetConsommationPdlKpi:
    """Tests for get_consommation_pdl_kpi function."""

    @staticmethod
    def _mock_pdl(unit: str = "kwh"):
        """Build a minimal PDL mock exposing id and unit."""
        pdl = MagicMock()
        pdl.id = uuid4()
        pdl.unit = unit
        return pdl

    @staticmethod
    def _mock_results(dernier, conflit_rows, sums):
        """Build the three mocked db.execute results (dernier, conflits, sums)."""
        dernier_result = MagicMock()
        dernier_result.scalar_one_or_none.return_value = dernier
        conflits_result = MagicMock()
        conflits_result.all.return_value = conflit_rows
        sums_result = MagicMock()
        sums_result.one.return_value = sums
        return [dernier_result, conflits_result, sums_result]

    @pytest.mark.asyncio
    async def test_no_entry_returns_null_values(self):
        """A PDL without any entry yields null totals but zeroed aggregates."""
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(
            side_effect=self._mock_results(None, [], (0.0, 0.0, 0, 0, False))
        )

        kpi = await get_consommation_pdl_kpi(
            mock_db, self._mock_pdl(), today=date(2026, 6, 12)
        )

        assert kpi.annee_courante is None
        assert kpi.dernier_releve is None
        assert kpi.conflits.nombre == 0
        assert kpi.conflits.mois == []
        assert kpi.couverture_mois.mois_couverts == 0
        assert kpi.couverture_mois.mois_total == 12
        assert kpi.couverture_mois.saisies_manuelles == 0

    @pytest.mark.asyncio
    async def test_kpi_with_entries(self):
        """KPIs expose the reference-period sums, latest entry and coverage.

        On a June date, the period spans Jan 1st → end of May (previous month).
        """
        mock_db = AsyncMock()

        mock_dernier = MagicMock()
        mock_dernier.annee = 2026
        mock_dernier.mois = 5
        mock_dernier.consommation = 1100.0
        mock_dernier.cout = 165.0

        mock_db.execute = AsyncMock(
            side_effect=self._mock_results(
                mock_dernier,
                [(2025, 5), (2026, 6)],
                (5230.5, 812.4, 9, 2, False),
            )
        )

        kpi = await get_consommation_pdl_kpi(
            mock_db, self._mock_pdl(unit="kwh"), today=date(2026, 6, 12)
        )

        assert kpi.annee_courante.quantite == 5230.5
        assert kpi.annee_courante.cout == 812.4
        assert kpi.annee_courante.unite == "kwh"
        assert kpi.annee_courante.couverture.du == date(2026, 1, 1)
        assert kpi.annee_courante.couverture.au == date(2026, 5, 31)
        assert kpi.dernier_releve.libelle == "mai 2026"
        assert kpi.dernier_releve.quantite == 1100.0
        assert kpi.dernier_releve.cout == 165.0
        assert kpi.dernier_releve.unite == "kwh"
        assert kpi.conflits.nombre == 2
        assert [(m.annee, m.mois) for m in kpi.conflits.mois] == [(2025, 5), (2026, 6)]
        assert kpi.conflits.mois[0].libelle == "mai 2025"
        assert kpi.conflits.mois[1].libelle == "juin 2026"
        assert kpi.couverture_mois.mois_couverts == 9
        assert kpi.couverture_mois.saisies_manuelles == 2

    @pytest.mark.asyncio
    async def test_kpi_annual_total_covers_the_elapsed_months(self):
        """GIVEN an imported yearly total as the only row of the reference year
        WHEN the KPIs are computed on a June date
        THEN the five elapsed months count as covered and the latest entry is
        labelled as the year."""
        mock_db = AsyncMock()
        mock_dernier = MagicMock()
        mock_dernier.annee = 2026
        mock_dernier.mois = 1
        mock_dernier.periodicite = "annuelle"
        mock_dernier.consommation = 12000.0
        mock_dernier.cout = None
        mock_db.execute = AsyncMock(
            side_effect=self._mock_results(mock_dernier, [], (12000.0, 0.0, 1, 1, True))
        )

        kpi = await get_consommation_pdl_kpi(
            mock_db, self._mock_pdl(), today=date(2026, 6, 12)
        )

        assert kpi.couverture_mois.mois_couverts == 5
        assert kpi.dernier_releve.libelle == "Année 2026"
        assert kpi.dernier_releve.mois == 1

    @pytest.mark.asyncio
    async def test_kpi_in_january_falls_back_to_previous_year(self):
        """In January, the reference period is the full previous year."""
        mock_db = AsyncMock()

        mock_dernier = MagicMock()
        mock_dernier.annee = 2025
        mock_dernier.mois = 12
        mock_dernier.consommation = 900.0
        mock_dernier.cout = 135.0

        mock_db.execute = AsyncMock(
            side_effect=self._mock_results(
                mock_dernier, [], (12000.0, 1800.0, 12, 12, False)
            )
        )

        kpi = await get_consommation_pdl_kpi(
            mock_db, self._mock_pdl(), today=date(2026, 1, 15)
        )

        assert kpi.annee_courante.quantite == 12000.0
        assert kpi.annee_courante.couverture.du == date(2025, 1, 1)
        assert kpi.annee_courante.couverture.au == date(2025, 12, 31)
        assert kpi.dernier_releve.libelle == "décembre 2025"


class TestGetPdlForConsommation:
    """Tests for get_pdl_for_consommation function."""

    @pytest.mark.asyncio
    async def test_pdl_not_found_raises_error(self):
        """PDL not found raises PDLNotFoundError."""
        # GIVEN a mock db that returns None
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        pdl_id = uuid4()

        # WHEN getting PDL for consommation
        # THEN PDLNotFoundError is raised
        with pytest.raises(PDLNotFoundError) as exc_info:
            await get_pdl_for_consommation(mock_db, pdl_id)

        assert str(pdl_id) in str(exc_info.value.message)

    @pytest.mark.asyncio
    async def test_pdl_hors_reseau_raises_error(self):
        """PDL that is hors_reseau raises PDLNotNetworkError."""
        # GIVEN a mock db that returns a PDL with hors_reseau class
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.hors_reseau

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting PDL for consommation
        # THEN PDLNotNetworkError is raised
        with pytest.raises(PDLNotNetworkError) as exc_info:
            await get_pdl_for_consommation(mock_db, mock_pdl.id)

        assert exc_info.value.energy_class == "hors_reseau"

    @pytest.mark.asyncio
    async def test_pdl_electricite_success(self):
        """PDL with electricite class is returned successfully."""
        # GIVEN a mock db that returns a PDL with electricite class
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.electricite

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting PDL for consommation
        result = await get_pdl_for_consommation(mock_db, mock_pdl.id)

        # THEN the PDL is returned
        assert result == mock_pdl
        assert result.energy_class == PDLClassEnum.electricite

    @pytest.mark.asyncio
    async def test_pdl_gaz_naturel_success(self):
        """PDL with gaz_naturel class is returned successfully."""
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.gaz_naturel

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await get_pdl_for_consommation(mock_db, mock_pdl.id)

        assert result == mock_pdl
        assert result.energy_class == PDLClassEnum.gaz_naturel

    @pytest.mark.asyncio
    async def test_pdl_rcu_rfu_success(self):
        """PDL with rcu_rfu class is returned successfully."""
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.rcu_rfu

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        result = await get_pdl_for_consommation(mock_db, mock_pdl.id)

        assert result == mock_pdl
        assert result.energy_class == PDLClassEnum.rcu_rfu

    @pytest.mark.asyncio
    async def test_op_id_scope_is_applied_to_the_query(self):
        """With an OP scope, the lookup filters on op_id and hides other OPs."""
        # GIVEN a mock db returning no PDL (the OP filter excludes it)
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting a PDL scoped to an OP
        # THEN it is reported as not found
        with pytest.raises(PDLNotFoundError):
            await get_pdl_for_consommation(mock_db, uuid4(), op_id="123456789")

        # AND the generated query is scoped to that OP
        stmt = mock_db.execute.call_args.args[0]
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "AND pdl.op_id = '123456789'" in sql

    @pytest.mark.asyncio
    async def test_without_op_id_scope_the_query_is_not_filtered(self):
        """Without an OP scope, the lookup stays OP-agnostic (create/import)."""
        # GIVEN a mock db returning a network PDL
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.electricite

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting the PDL without a scope
        result = await get_pdl_for_consommation(mock_db, mock_pdl.id)

        # THEN it is returned, without any op_id predicate
        assert result == mock_pdl
        stmt = mock_db.execute.call_args.args[0]
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "AND pdl.op_id" not in sql


class TestNormalizeApiNature:
    """Tests for the provider nature-code normalization (upsert_from_api)."""

    def test_known_codes_are_kept(self):
        assert _normalize_api_nature("B") == "B"
        assert _normalize_api_nature("E") == "E"

    def test_unknown_codes_become_none(self):
        """Unknown codes (e.g. SGE 'BRUT') and empty values are dropped."""
        assert _normalize_api_nature("BRUT") is None
        assert _normalize_api_nature("") is None
        assert _normalize_api_nature(None) is None


class TestKeepReleve:
    """Tests for the DB-check guard applied to API readings."""

    def test_valid_releve_is_kept(self):
        releve = ReleveAPI(annee=2025, mois=1, valeur=100.0)
        assert _keep_releve(releve, 100.0) is True

    def test_out_of_range_releves_are_dropped(self):
        """Readings that would violate the annee_min, mois_valide or
        consommation_api_positive check constraints are dropped."""
        assert _keep_releve(ReleveAPI(annee=2019, mois=1, valeur=100.0), 100.0) is False
        assert (
            _keep_releve(ReleveAPI(annee=2025, mois=13, valeur=100.0), 100.0) is False
        )
        assert _keep_releve(ReleveAPI(annee=2025, mois=0, valeur=100.0), 100.0) is False
        assert _keep_releve(ReleveAPI(annee=2025, mois=1, valeur=-1.0), -1.0) is False

    def test_zero_releve_is_kept(self):
        """A month at 0 kWh is a legitimate reading (unoccupied building)."""
        assert _keep_releve(ReleveAPI(annee=2025, mois=1, valeur=0.0), 0.0) is True


class TestConversionKwh:
    """quantite_kwh of the network aggregations: one rate for the PDL's unit
    (always kWh), applied before the allocation rate and the single rounding."""

    TODAY = date(2026, 6, 12)
    _make_conso = staticmethod(TestGetConsommationsPdlMensuellesBySite._make_conso)

    def test_network_gas_months_are_converted_from_pcs_to_pci(self):
        """GIVEN a network gas PDL (kWh PCS) attached at 100 %
        WHEN its months are prorated
        THEN quantite_kwh is quantite × 0,90."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)]

        (janvier,) = proratiser_mois(
            rows, 100.0, type_energie="gaz_naturel", unit="kwh"
        )

        assert janvier.quantite == 1000.0
        assert janvier.quantite_kwh == 900.0

    def test_operat_gas_months_are_not_converted_again(self):
        """GIVEN a network gas PDL imported from Operat (kWh already final)
        WHEN its months are prorated
        THEN quantite_kwh equals quantite: the 0,90 rate is not applied twice."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)]

        (janvier,) = proratiser_mois(
            rows, 100.0, type_energie="gaz_naturel", unit="kwh", source="operat"
        )

        assert janvier.quantite == 1000.0
        assert janvier.quantite_kwh == 1000.0

    def test_adjusted_kwh_is_the_converted_value_times_the_climatic_factor(self):
        """GIVEN a network gas month of 1 000 kWh PCS and a January factor of 1,2
        WHEN the month is prorated
        THEN quantite_kwh_ajustee is 900 × 1,2 (conversion then adjustment)."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)]
        facteur = MagicMock(facteur=1.2, est_complet=True, methode="calcul_dju")
        facteurs = FacteurIndex({(2025, 1): facteur}, None, None)

        (janvier,) = proratiser_mois(
            rows, 100.0, facteurs=facteurs, type_energie="gaz_naturel", unit="kwh"
        )

        assert janvier.consommation_ajustee == 1200.0
        assert janvier.quantite_kwh == 900.0
        assert janvier.quantite_kwh_ajustee == 1080.0

    def test_adjusted_kwh_of_the_year_is_the_adjusted_total_times_the_rate(self):
        """GIVEN two gas months of 1 000 kWh with factors 1,2 and 1,0 at 50 %
        WHEN the year is aggregated
        THEN quantite_kwh_ajustee = (1 200 + 1 000) × 0,90 × 0,5."""
        pdl_id = uuid4()
        rows = [
            self._make_conso(pdl_id, 2025, 1, consommation=1000.0),
            self._make_conso(pdl_id, 2025, 2, consommation=1000.0),
        ]
        facteurs = FacteurIndex(
            {
                (2025, 1): MagicMock(facteur=1.2, est_complet=True),
                (2025, 2): MagicMock(facteur=1.0, est_complet=True),
            },
            None,
            None,
        )

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows,
                self.TODAY,
                taux=50.0,
                facteurs=facteurs,
                type_energie="gaz_naturel",
                unit="kwh",
            )
        }

        assert by_year[2025].quantite_ajustee == 1100.0
        assert by_year[2025].quantite_kwh_ajustee == 990.0
        assert by_year[2024].quantite_kwh_ajustee is None

    def test_electricity_months_pass_through(self):
        """GIVEN an electricity PDL attached at 70 %
        WHEN its months are prorated
        THEN quantite_kwh equals quantite."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=1234.56)]

        (janvier,) = proratiser_mois(rows, 70.0, type_energie="electricite", unit="kwh")

        assert janvier.quantite == 864.19
        assert janvier.quantite_kwh == 864.19

    def test_year_is_converted_then_prorated_and_rounded_once(self):
        """GIVEN twelve months of 10,005 kWh PCS of gas on a PDL at 70 %
        WHEN the year is aggregated
        THEN quantite_kwh = 120,06 × 0,90 × 0,7 rounded once (not 12 roundings)."""
        pdl_id = uuid4()
        rows = [
            self._make_conso(pdl_id, 2024, m, consommation=10.005) for m in range(1, 13)
        ]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows, self.TODAY, taux=70.0, type_energie="gaz_naturel", unit="kwh"
            )
        }

        assert by_year[2024].quantite == round(12 * 10.005 * 0.7, 2)
        assert by_year[2024].quantite_kwh == round(12 * 10.005 * 0.9 * 0.7, 2)
        assert by_year[2023].quantite_kwh == 0.0

    def test_heat_network_uses_its_own_rate(self):
        """GIVEN a RCU PDL
        WHEN the year is aggregated
        THEN quantite_kwh is quantite × 0,77."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=1000.0)]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(rows, self.TODAY, type_energie="rcu", unit="kwh")
        }

        assert by_year[2025].quantite_kwh == 770.0

    def test_a_rate_change_applies_to_every_year(self, monkeypatch):
        """GIVEN gas months stored in 2023 and 2025
        WHEN the gas rate of the table changes (new decree)
        THEN both years are recomputed with the new rate: no versioning, the
        change is retroactive by construction."""
        pdl_id = uuid4()
        rows = [
            self._make_conso(pdl_id, 2023, 1, consommation=1000.0),
            self._make_conso(pdl_id, 2025, 1, consommation=1000.0),
        ]
        key = (EnergyTypeEnum.gaz_naturel, EnergyStorageUnitEnum.kwh)
        monkeypatch.setitem(UNIT_TO_KWH_RATE, key, 0.5)

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows, self.TODAY, type_energie="gaz_naturel", unit="kwh"
            )
        }

        assert by_year[2023].quantite_kwh == 500.0
        assert by_year[2025].quantite_kwh == 500.0

    def test_unknown_pair_leaves_kwh_null_but_keeps_quantite(self):
        """GIVEN a PDL whose energy/unit has no rate
        WHEN its months and years are aggregated
        THEN quantite is computed and quantite_kwh is None."""
        pdl_id = uuid4()
        rows = [self._make_conso(pdl_id, 2025, 1, consommation=500.0)]

        (janvier,) = proratiser_mois(rows, 100.0, type_energie="inconnu", unit="kwh")
        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows, self.TODAY, type_energie="inconnu", unit="kwh"
            )
        }

        assert janvier.quantite == 500.0
        assert janvier.quantite_kwh is None
        assert by_year[2025].quantite == 500.0
        assert by_year[2025].quantite_kwh is None

    @staticmethod
    def _stored_row(consommation: float):
        now = datetime(2025, 2, 1, tzinfo=UTC)
        return SimpleNamespace(
            id=uuid4(),
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=consommation,
            cout=None,
            consommation_api=None,
            source_retenue=None,
            periodicite="mensuelle",
            created_at=now,
            updated_at=now,
        )

    def test_row_response_carries_the_rate_and_the_kwh(self):
        """GIVEN a stored month of 1 000 kWh PCS on a network gas PDL
        WHEN turned into a response without climatic factors
        THEN facteur_kwh is 0,90 and quantite_kwh 900."""
        item = to_response(
            self._stored_row(1000.0), None, type_energie="gaz_naturel", unit="kwh"
        )

        assert item.facteur_kwh == 0.9
        assert item.quantite_kwh == 900.0
        assert item.consommation == 1000.0
        assert item.consommation_ajustee is None

    def test_row_response_without_rate_leaves_both_fields_null(self):
        """GIVEN a stored month on a PDL whose pair has no rate
        WHEN turned into a response
        THEN facteur_kwh and quantite_kwh are None."""
        item = to_response(
            self._stored_row(1000.0), None, type_energie="inconnu", unit="kwh"
        )

        assert item.facteur_kwh is None
        assert item.quantite_kwh is None


class TestResolveCorrectionAction:
    """Which action corrects a month without leaving the row in conflict."""

    @staticmethod
    def _row(consommation, consommation_api, source_retenue=None):
        return SimpleNamespace(
            consommation=consommation,
            consommation_api=consommation_api,
            source_retenue=source_retenue,
        )

    def test_no_row_is_created(self):
        # GIVEN no row for the month
        # WHEN resolving the correction
        # THEN a manual entry is created
        assert (
            resolve_correction_action(None, 1520.0)
            == ConsommationCorrectionActionEnum.creee
        )

    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            # manual only: PATCH of the manual value
            ((1200.0, None, None), ConsommationCorrectionActionEnum.corrigee),
            # already a manual correction: stays manual on PATCH
            ((1200.0, 1300.0, "manuelle"), ConsommationCorrectionActionEnum.corrigee),
            # telemetered value retained: PATCH flips to a manual correction
            ((None, 1300.0, "api"), ConsommationCorrectionActionEnum.corrigee),
            # telemetered without retained source: PATCH would leave a conflict
            ((None, 1300.0, None), ConsommationCorrectionActionEnum.arbitree),
            # unresolved conflict: only an arbitration resolves it
            ((1200.0, 1300.0, None), ConsommationCorrectionActionEnum.arbitree),
        ],
    )
    def test_existing_row(self, row, expected):
        # GIVEN an existing row in a given state
        # WHEN correcting it to a value different from the telemetered one
        # THEN the action is the one that leaves no conflict
        assert resolve_correction_action(self._row(*row), 1520.0) == expected

    def test_value_equal_to_the_telemetered_one_needs_no_arbitration(self):
        # GIVEN a telemetered month with no retained source
        row = self._row(None, 1520.004)

        # WHEN correcting it to the telemetered value (rounded to 2 decimals)
        # THEN a plain PATCH suffices: equal values are not a conflict
        assert (
            resolve_correction_action(row, 1520.0)
            == ConsommationCorrectionActionEnum.corrigee
        )
