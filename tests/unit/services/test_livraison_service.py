"""Unit tests for livraison service."""

from collections import namedtuple
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.enums.agregation_annuelle_statut import LivraisonAgregationStatutEnum
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.pdl_class import PDLClassEnum
from app.exceptions.livraison_pdl import InvalidUnitForEnergyTypeError
from app.exceptions.pdl import PDLNotFoundError, PDLNotOffNetworkError
from app.services import (
    ajustement_climatique as ajustement_service,
    livraison_pdl as livraison_pdl_module,
)
from app.services.ajustement_climatique import FacteurIndex
from app.services.livraison_pdl import (
    agreger_par_annee,
    agreger_par_mois,
    get_agregations_annuelles,
    get_agregations_annuelles_by_site,
    get_livraisons_mensuelles_by_site,
    get_pdl_for_livraison,
    list_allowed_units_for_energy_type,
    to_response,
    validate_unit_for_pdl,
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
        livraison_pdl_module,
        "queue_pdl_sites_climat_refresh",
        AsyncMock(return_value=0),
    )


def _facteur_row(annee, mois, facteur, est_complet=True):
    row = MagicMock()
    row.annee = annee
    row.mois = mois
    row.facteur = facteur
    row.est_complet = est_complet
    row.methode = "calcul_dju"
    row.djch_reel = 160.0
    row.djch_normale = 200.0
    row.djfr_reel = 0.0
    row.djfr_normale = 5.0
    return row


class TestGetAllowedUnitsForEnergyType:
    """Tests for list_allowed_units_for_energy_type helper function."""

    def test_forced_unit_electricite(self):
        """Test electricite returns only kWh (forced unit)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.electricite)
        assert result == ["kwh"]

    def test_choice_units_gaz_naturel(self):
        """Test gaz_naturel returns kWh (default, first) and m3."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.gaz_naturel)
        assert result == ["kwh", "m3"]

    def test_forced_unit_rcu(self):
        """Test RCU returns only kWh (forced unit)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.rcu)
        assert result == ["kwh"]

    def test_forced_unit_charbon(self):
        """Test charbon returns only kWh (forced unit)."""
        result = list_allowed_units_for_energy_type(
            EnergyTypeEnum.charbon_agglomeres_briquettes
        )
        assert result == ["kwh"]

    def test_choice_units_fioul_domestique(self):
        """Test fioul returns L and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.fioul_domestique)
        assert result == ["litre", "kwh"]

    def test_choice_units_propane(self):
        """Test propane returns m3, kg, and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.propane)
        assert result == ["m3", "kg", "kwh"]

    def test_choice_units_butane(self):
        """Test butane returns m3, kg, and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.butane)
        assert result == ["m3", "kg", "kwh"]

    def test_choice_units_bois_buches(self):
        """Test bois_buches returns stere and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.bois_buches)
        assert result == ["stere", "kwh"]

    def test_choice_units_pellets(self):
        """Test pellets returns kg and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.pellets)
        assert result == ["kg", "kwh"]

    def test_choice_units_gaz_naturel_liquefie(self):
        """Test GNL returns m3, kg, and kWh (choice units)."""
        result = list_allowed_units_for_energy_type(EnergyTypeEnum.gaz_naturel_liquefie)
        assert result == ["m3", "kg", "kwh"]


class TestValidateUnitForPdl:
    """Tests for validate_unit_for_pdl function."""

    def test_no_unit_provided_uses_pdl_default(self):
        """When no unit is provided, use PDL's default unit."""
        # GIVEN a PDL with unit L and fioul energy type
        pdl = MagicMock()
        pdl.unit = "litre"
        pdl.type_energie = EnergyTypeEnum.fioul_domestique

        # WHEN validating with no unit
        result = validate_unit_for_pdl(pdl, None)

        # THEN the PDL's default unit is returned
        assert result == "litre"

    def test_valid_unit_for_fioul(self):
        """Valid unit for fioul (L) is accepted."""
        # GIVEN a PDL with fioul energy type
        pdl = MagicMock()
        pdl.unit = "litre"
        pdl.type_energie = EnergyTypeEnum.fioul_domestique

        # WHEN validating with L unit
        result = validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.litre)

        # THEN L is returned
        assert result == "litre"

    def test_valid_kwh_unit_for_fioul(self):
        """kWh unit for fioul is accepted (alternative unit)."""
        # GIVEN a PDL with fioul energy type
        pdl = MagicMock()
        pdl.unit = "litre"
        pdl.type_energie = EnergyTypeEnum.fioul_domestique

        # WHEN validating with kWh unit
        result = validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.kwh)

        # THEN kWh is returned
        assert result == "kwh"

    def test_valid_unit_for_propane_kg(self):
        """kg unit for propane is accepted."""
        pdl = MagicMock()
        pdl.unit = "m3"
        pdl.type_energie = EnergyTypeEnum.propane

        result = validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.kg)
        assert result == "kg"

    def test_valid_unit_for_propane_m3(self):
        """m3 unit for propane is accepted."""
        pdl = MagicMock()
        pdl.unit = "m3"
        pdl.type_energie = EnergyTypeEnum.propane

        result = validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.m3)
        assert result == "m3"

    def test_valid_unit_for_bois_stere(self):
        """stere unit for bois_buches is accepted."""
        pdl = MagicMock()
        pdl.unit = "stere"
        pdl.type_energie = EnergyTypeEnum.bois_buches

        result = validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.stere)
        assert result == "stere"

    def test_invalid_unit_for_fioul_raises_error(self):
        """Invalid unit for fioul (stere) raises error."""
        # GIVEN a PDL with fioul energy type
        pdl = MagicMock()
        pdl.unit = "litre"
        pdl.type_energie = EnergyTypeEnum.fioul_domestique

        # WHEN validating with invalid stere unit
        # THEN InvalidUnitForEnergyTypeError is raised
        with pytest.raises(InvalidUnitForEnergyTypeError) as exc_info:
            validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.stere)

        assert exc_info.value.unit == "stere"
        assert exc_info.value.energy_type == "fioul_domestique"
        assert exc_info.value.allowed_units == ["litre", "kwh"]

    def test_invalid_unit_for_bois_raises_error(self):
        """Invalid unit for bois_buches (L) raises error."""
        pdl = MagicMock()
        pdl.unit = "stere"
        pdl.type_energie = EnergyTypeEnum.bois_buches

        with pytest.raises(InvalidUnitForEnergyTypeError) as exc_info:
            validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.litre)

        assert exc_info.value.unit == "litre"
        assert exc_info.value.energy_type == "bois_buches"
        assert exc_info.value.allowed_units == ["stere", "kwh"]

    def test_invalid_unit_for_propane_stere_raises_error(self):
        """Invalid unit for propane (stere) raises error."""
        pdl = MagicMock()
        pdl.unit = "m3"
        pdl.type_energie = EnergyTypeEnum.propane

        with pytest.raises(InvalidUnitForEnergyTypeError) as exc_info:
            validate_unit_for_pdl(pdl, EnergyStorageUnitEnum.stere)

        assert exc_info.value.unit == "stere"
        assert exc_info.value.energy_type == "propane"
        assert exc_info.value.allowed_units == ["m3", "kg", "kwh"]


class TestGetPdlForLivraison:
    """Tests for get_pdl_for_livraison function."""

    @pytest.mark.asyncio
    async def test_pdl_not_found_raises_error(self):
        """PDL not found raises PDLNotFoundError."""
        # GIVEN a mock db that returns None
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        pdl_id = uuid4()

        # WHEN getting PDL for livraison
        # THEN PDLNotFoundError is raised
        with pytest.raises(PDLNotFoundError) as exc_info:
            await get_pdl_for_livraison(mock_db, pdl_id)

        assert str(pdl_id) in str(exc_info.value.message)

    @pytest.mark.asyncio
    async def test_pdl_not_off_network_raises_error(self):
        """PDL that is not off-network raises PDLNotOffNetworkError."""
        # GIVEN a mock db that returns a PDL with electricite class
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.electricite

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting PDL for livraison
        # THEN PDLNotOffNetworkError is raised
        with pytest.raises(PDLNotOffNetworkError) as exc_info:
            await get_pdl_for_livraison(mock_db, mock_pdl.id)

        assert exc_info.value.energy_class == "electricite"

    @pytest.mark.asyncio
    async def test_pdl_gaz_naturel_raises_error(self):
        """PDL with gaz_naturel class raises PDLNotOffNetworkError."""
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.gaz_naturel

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        with pytest.raises(PDLNotOffNetworkError) as exc_info:
            await get_pdl_for_livraison(mock_db, mock_pdl.id)

        assert exc_info.value.energy_class == "gaz_naturel"

    @pytest.mark.asyncio
    async def test_pdl_rcu_rfu_raises_error(self):
        """PDL with rcu_rfu class raises PDLNotOffNetworkError."""
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.rcu_rfu

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        with pytest.raises(PDLNotOffNetworkError) as exc_info:
            await get_pdl_for_livraison(mock_db, mock_pdl.id)

        assert exc_info.value.energy_class == "rcu_rfu"

    @pytest.mark.asyncio
    async def test_pdl_off_network_success(self):
        """PDL with hors_reseau class is returned successfully."""
        # GIVEN a mock db that returns a PDL with hors_reseau class
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.hors_reseau
        mock_pdl.type_energie = EnergyTypeEnum.fioul_domestique

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting PDL for livraison
        result = await get_pdl_for_livraison(mock_db, mock_pdl.id)

        # THEN the PDL is returned
        assert result == mock_pdl
        assert result.energy_class == PDLClassEnum.hors_reseau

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
            await get_pdl_for_livraison(mock_db, uuid4(), op_id="123456789")

        # AND the generated query is scoped to that OP
        stmt = mock_db.execute.call_args.args[0]
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "AND pdl.op_id = '123456789'" in sql

    @pytest.mark.asyncio
    async def test_without_op_id_scope_the_query_is_not_filtered(self):
        """Without an OP scope, the lookup stays OP-agnostic (create/import)."""
        # GIVEN a mock db returning an off-network PDL
        mock_db = AsyncMock()
        mock_pdl = MagicMock()
        mock_pdl.id = uuid4()
        mock_pdl.energy_class = PDLClassEnum.hors_reseau
        mock_pdl.type_energie = EnergyTypeEnum.fioul_domestique

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pdl
        mock_db.execute = AsyncMock(return_value=mock_result)

        # WHEN getting the PDL without a scope
        result = await get_pdl_for_livraison(mock_db, mock_pdl.id)

        # THEN it is returned, without any op_id predicate
        assert result == mock_pdl
        stmt = mock_db.execute.call_args.args[0]
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "AND pdl.op_id" not in sql


class TestGetAgregationsAnnuelles:
    """Tests for get_agregations_annuelles function."""

    @staticmethod
    def _make_row(annee, mois, jour, quantite=1000.0):
        row = MagicMock()
        row.date_livraison = date(annee, mois, jour)
        row.quantite_livree = quantite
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
        """A PDL without any delivery still exposes every year from 2021 to
        the current year: past years are 'aucune_livraison', the current
        year 'annee_en_cours', all with zero quantity and count."""
        aggregations = await get_agregations_annuelles(
            self._mock_db([]), uuid4(), today=date(2026, 6, 12)
        )

        assert [(a.annee, a.statut) for a in aggregations] == [
            (2021, LivraisonAgregationStatutEnum.aucune_livraison),
            (2022, LivraisonAgregationStatutEnum.aucune_livraison),
            (2023, LivraisonAgregationStatutEnum.aucune_livraison),
            (2024, LivraisonAgregationStatutEnum.aucune_livraison),
            (2025, LivraisonAgregationStatutEnum.aucune_livraison),
            (2026, LivraisonAgregationStatutEnum.annee_en_cours),
        ]
        for aggregation in aggregations:
            assert aggregation.quantite == 0.0
            assert aggregation.nombre_livraisons == 0

    @pytest.mark.asyncio
    async def test_years_before_first_delivery_are_included_from_2021(self):
        """Years between 2021 and the first delivery are 'aucune_livraison'."""
        rows = [self._make_row(2024, 1, 15, quantite=1000.0)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        assert [a.annee for a in aggregations] == [2021, 2022, 2023, 2024, 2025, 2026]
        by_year = self._by_year(aggregations)
        for annee in (2021, 2022, 2023):
            assert (
                by_year[annee].statut == LivraisonAgregationStatutEnum.aucune_livraison
            )
            assert by_year[annee].quantite == 0.0
            assert by_year[annee].nombre_livraisons == 0
        assert by_year[2024].statut == LivraisonAgregationStatutEnum.renseignee

    @pytest.mark.asyncio
    async def test_deliveries_before_2021_extend_the_range(self):
        """2021 is a floor, not a filter: an earlier delivery makes the
        series start on its year."""
        rows = [self._make_row(2019, 3, 1, quantite=700.0)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        assert [a.annee for a in aggregations] == list(range(2019, 2027))
        by_year = self._by_year(aggregations)
        assert by_year[2019].statut == LivraisonAgregationStatutEnum.renseignee
        assert by_year[2019].quantite == 700.0
        assert by_year[2020].statut == LivraisonAgregationStatutEnum.aucune_livraison

    @pytest.mark.asyncio
    async def test_past_years_and_current_year(self):
        """Past delivery years are 'renseignee', the current year is
        'annee_en_cours', and a gap year is 'aucune_livraison'. Each entry
        carries the number of deliveries recorded on the year."""
        rows = [
            self._make_row(2024, 1, 15, quantite=1000.0),
            self._make_row(2026, 2, 10, quantite=500.0),
            self._make_row(2026, 4, 5, quantite=300.0),
        ]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        by_year = self._by_year(aggregations)
        assert by_year[2024].statut == LivraisonAgregationStatutEnum.renseignee
        assert by_year[2025].statut == LivraisonAgregationStatutEnum.aucune_livraison
        assert by_year[2026].statut == LivraisonAgregationStatutEnum.annee_en_cours
        assert by_year[2024].quantite == 1000.0
        assert by_year[2025].quantite == 0.0
        assert by_year[2026].quantite == 800.0
        assert by_year[2024].nombre_livraisons == 1
        assert by_year[2025].nombre_livraisons == 0
        assert by_year[2026].nombre_livraisons == 2

    @pytest.mark.asyncio
    async def test_current_year_without_delivery_is_annee_en_cours(self):
        """A current year without any delivery is not yet 'aucune_livraison'."""
        rows = [self._make_row(2025, 12, 1, quantite=1000.0)]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        by_year = self._by_year(aggregations)
        assert by_year[2025].statut == LivraisonAgregationStatutEnum.renseignee
        assert by_year[2026].statut == LivraisonAgregationStatutEnum.annee_en_cours
        assert by_year[2026].quantite == 0.0
        assert by_year[2026].nombre_livraisons == 0

    @pytest.mark.asyncio
    async def test_nombre_livraisons_sums_delivery_rows(self):
        """The count reflects the number of delivery rows, not the quantity."""
        rows = [
            self._make_row(2025, 1, 15, quantite=100.0),
            self._make_row(2025, 2, 15, quantite=200.0),
            self._make_row(2025, 3, 15, quantite=300.0),
            self._make_row(2025, 4, 15, quantite=400.0),
        ]

        aggregations = await get_agregations_annuelles(
            self._mock_db(rows), uuid4(), today=date(2026, 6, 12)
        )

        aggregation = self._by_year(aggregations)[2025]
        assert aggregation.nombre_livraisons == 4
        assert aggregation.quantite == 1000.0


_PDLRow = namedtuple(
    "_PDLRow",
    "id pdl_identifier type_energie energy_class unit taux source",
    defaults=("utilisateur",),
)


class TestGetLivraisonsMensuellesBySite:
    """Tests for get_livraisons_mensuelles_by_site (Python assembly)."""

    @staticmethod
    def _make_row(pdl_id, jour: date, quantite=1000.0, cout=None):
        row = MagicMock()
        row.id = uuid4()
        row.pdl_id = pdl_id
        row.date_livraison = jour
        row.quantite_livree = quantite
        row.cout = cout
        return row

    @staticmethod
    def _mock_db(pdl_rows, livraison_rows):
        pdl_result = MagicMock()
        pdl_result.all.return_value = list(pdl_rows)
        livraison_result = MagicMock()
        livraison_result.scalars.return_value = list(livraison_rows)
        db = AsyncMock()
        db.execute = AsyncMock(side_effect=[pdl_result, livraison_result])
        return db

    @staticmethod
    def _pdl_row(pdl_id, taux, identifier="FIOUL1"):
        return _PDLRow(
            pdl_id,
            identifier,
            EnergyTypeEnum.fioul_domestique,
            PDLClassEnum.hors_reseau,
            "litre",
            taux,
        )

    @pytest.mark.asyncio
    async def test_no_pdl_returns_empty_without_second_query(self):
        db = self._mock_db([], [])

        assert await get_livraisons_mensuelles_by_site(db, uuid4()) == []
        assert db.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_month_is_summed_then_prorated_and_rounded_once(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 70.0)],
            [
                self._make_row(pdl_id, date(2025, 1, 5), quantite=1000.0, cout=600.0),
                self._make_row(pdl_id, date(2025, 1, 25), quantite=234.56, cout=400.0),
            ],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert len(items) == 1
        item = items[0]
        assert item.pdl_id == pdl_id
        assert item.pdl_identifier == "FIOUL1"
        assert item.type_energie == EnergyTypeEnum.fioul_domestique
        assert item.unit == "litre"
        assert item.taux_affectation == 70.0
        assert [
            (m.annee, m.mois, m.quantite, m.cout, m.nombre_livraisons)
            for m in item.livraisons
        ] == [(2025, 1, 864.19, 700.0, 2)]

    @pytest.mark.asyncio
    async def test_cost_is_null_unless_a_delivery_has_one(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 50.0)],
            [
                self._make_row(pdl_id, date(2025, 1, 10), quantite=100.0, cout=None),
                self._make_row(pdl_id, date(2025, 2, 10), quantite=100.0, cout=None),
                self._make_row(pdl_id, date(2025, 2, 20), quantite=100.0, cout=150.0),
            ],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert [(m.mois, m.quantite, m.cout) for m in items[0].livraisons] == [
            (1, 50.0, None),
            (2, 100.0, 75.0),
        ]

    @pytest.mark.asyncio
    async def test_months_are_sorted_by_year_then_month(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 100.0)],
            [
                self._make_row(pdl_id, date(2025, 3, 10)),
                self._make_row(pdl_id, date(2024, 6, 1)),
                self._make_row(pdl_id, date(2025, 1, 20)),
            ],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert [(m.annee, m.mois) for m in items[0].livraisons] == [
            (2024, 6),
            (2025, 1),
            (2025, 3),
        ]

    @pytest.mark.asyncio
    async def test_float_rate_sum_is_rounded(self):
        """A batiments-mode sum such as 33.33 + 33.33 is exposed as 66.66."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 33.33 + 33.33)],
            [self._make_row(pdl_id, date(2025, 1, 15), quantite=1000.0)],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert items[0].taux_affectation == 66.66
        assert items[0].livraisons[0].quantite == 666.6

    @pytest.mark.asyncio
    async def test_rate_zero_keeps_pdl_with_zero_quantities(self):
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 0.0)],
            [self._make_row(pdl_id, date(2025, 1, 15), quantite=1000.0, cout=10.0)],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert items[0].taux_affectation == 0.0
        assert items[0].livraisons[0].quantite == 0.0
        assert items[0].livraisons[0].cout == 0.0
        assert items[0].livraisons[0].nombre_livraisons == 1

    @pytest.mark.asyncio
    async def test_pdl_without_rows_has_empty_livraisons(self):
        with_rows = uuid4()
        without_rows = uuid4()
        db = self._mock_db(
            [
                self._pdl_row(with_rows, 100.0, "FIOUL1"),
                self._pdl_row(without_rows, 100.0, "FIOUL2"),
            ],
            [self._make_row(with_rows, date(2025, 1, 15))],
        )

        items = await get_livraisons_mensuelles_by_site(db, uuid4())

        assert [(i.pdl_identifier, len(i.livraisons)) for i in items] == [
            ("FIOUL1", 1),
            ("FIOUL2", 0),
        ]


class TestGetAgregationsAnnuellesBySite:
    """Tests for get_agregations_annuelles_by_site (Python assembly)."""

    _make_row = staticmethod(TestGetLivraisonsMensuellesBySite._make_row)
    _mock_db = staticmethod(TestGetLivraisonsMensuellesBySite._mock_db)
    _pdl_row = staticmethod(TestGetLivraisonsMensuellesBySite._pdl_row)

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
                self._make_row(pdl_id, date(2024, 1, 15), quantite=1100.0),
                self._make_row(pdl_id, date(2024, 12, 1), quantite=134.56),
            ],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        assert len(items) == 1
        item = items[0]
        assert item.pdl_id == pdl_id
        assert item.pdl_identifier == "FIOUL1"
        assert item.type_energie == EnergyTypeEnum.fioul_domestique
        assert item.unit == "litre"
        assert item.taux_affectation == 70.0
        by_year = {a.annee: a for a in item.agregations}
        assert sorted(by_year) == [2021, 2022, 2023, 2024, 2025, 2026]
        assert by_year[2024].quantite == 864.19  # (1100 + 134.56) × 0.7
        assert by_year[2024].statut == LivraisonAgregationStatutEnum.renseignee
        assert by_year[2024].nombre_livraisons == 2

    @pytest.mark.asyncio
    async def test_statuses_and_counts_ignore_the_rate(self):
        """A PDL at 0 % keeps its real statuses and counts with zero quantities."""
        pdl_id = uuid4()
        db = self._mock_db(
            [self._pdl_row(pdl_id, 0.0)],
            [
                self._make_row(pdl_id, date(2024, 1, 15), quantite=100.0),
                self._make_row(pdl_id, date(2024, 2, 15), quantite=100.0),
            ],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        by_year = {a.annee: a for a in items[0].agregations}
        assert items[0].taux_affectation == 0.0
        assert by_year[2024].quantite == 0.0
        assert by_year[2024].statut == LivraisonAgregationStatutEnum.renseignee
        assert by_year[2024].nombre_livraisons == 2
        assert by_year[2025].statut == LivraisonAgregationStatutEnum.aucune_livraison
        assert by_year[2026].statut == LivraisonAgregationStatutEnum.annee_en_cours

    @pytest.mark.asyncio
    async def test_pdl_without_rows_exposes_whole_window(self):
        with_rows = uuid4()
        without_rows = uuid4()
        db = self._mock_db(
            [
                self._pdl_row(with_rows, 100.0, "FIOUL1"),
                self._pdl_row(without_rows, 100.0, "FIOUL2"),
            ],
            [self._make_row(with_rows, date(2025, 1, 15))],
        )

        items = await get_agregations_annuelles_by_site(
            db, uuid4(), today=date(2026, 6, 12)
        )

        assert [i.pdl_identifier for i in items] == ["FIOUL1", "FIOUL2"]
        empty = items[1].agregations
        assert [a.annee for a in empty] == [2021, 2022, 2023, 2024, 2025, 2026]
        assert [a.statut for a in empty] == [
            *([LivraisonAgregationStatutEnum.aucune_livraison] * 5),
            LivraisonAgregationStatutEnum.annee_en_cours,
        ]
        assert {a.quantite for a in empty} == {0.0}
        assert {a.nombre_livraisons for a in empty} == {0}

    @pytest.mark.asyncio
    async def test_matches_pdl_level_aggregation_at_full_rate(self):
        """At 100 % the site view is the PDL-level aggregation, unchanged."""
        pdl_id = uuid4()
        rows = [
            self._make_row(pdl_id, date(2024, m, 1), quantite=10.005)
            for m in range(1, 13)
        ]
        today = date(2026, 6, 12)

        site_items = await get_agregations_annuelles_by_site(
            self._mock_db([self._pdl_row(pdl_id, 100.0)], rows), uuid4(), today=today
        )
        pdl_result = MagicMock()
        pdl_result.scalars.return_value.all.return_value = rows
        pdl_db = AsyncMock()
        pdl_db.execute = AsyncMock(return_value=pdl_result)
        pdl_items = await get_agregations_annuelles(pdl_db, pdl_id, today=today)

        assert site_items[0].agregations == pdl_items


class TestConversionKwh:
    """quantite_kwh of the aggregations and facteur_kwh of a row: each
    delivery is converted on its own unit (annexe I rates), summed, then
    prorated and rounded once."""

    TODAY = date(2026, 6, 12)

    @staticmethod
    def _row(jour: date, quantite: float, unit: str):
        row = MagicMock()
        row.date_livraison = jour
        row.quantite_livree = quantite
        row.unit = unit
        row.cout = None
        return row

    def test_month_mixing_kg_and_kwh_converts_each_row_on_its_unit(self):
        """GIVEN a wood-chips PDL with 2 000 kg (× 2,7) and 3 000 kWh (× 1) in March
        WHEN the month is aggregated at 100 %
        THEN quantite stays the raw sum while quantite_kwh is 5 400 + 3 000."""
        rows = [
            self._row(date(2025, 3, 3), 2000.0, "kg"),
            self._row(date(2025, 3, 20), 3000.0, "kwh"),
        ]

        (mars,) = agreger_par_mois(
            rows, 100.0, type_energie=EnergyTypeEnum.plaquettes_forestieres.value
        )

        assert mars.quantite == 5000.0
        assert mars.quantite_kwh == 8400.0

    def test_month_is_converted_then_prorated_and_rounded_once(self):
        """GIVEN two fioul deliveries in litres and a 50 % allocation
        WHEN the month is aggregated
        THEN quantite_kwh = (sum × 9,97) × 0,5 rounded once, not per row."""
        rows = [
            self._row(date(2025, 1, 5), 333.333, "litre"),
            self._row(date(2025, 1, 25), 666.667, "litre"),
        ]

        (janvier,) = agreger_par_mois(
            rows, 50.0, type_energie=EnergyTypeEnum.fioul_domestique.value
        )

        assert janvier.quantite == 500.0
        assert janvier.quantite_kwh == round(1000.0 * 9.97 * 0.5, 2)

    def test_year_with_a_row_without_rate_has_no_kwh_total(self):
        """GIVEN a GNL PDL with one delivery in kg (12,553) and one in m³ (no rate)
        WHEN the year is aggregated
        THEN quantite_kwh is None for that year, other years are unaffected."""
        rows = [
            self._row(date(2024, 2, 1), 100.0, "kg"),
            self._row(date(2025, 2, 1), 100.0, "kg"),
            self._row(date(2025, 6, 1), 10.0, "m3"),
        ]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows,
                self.TODAY,
                type_energie=EnergyTypeEnum.gaz_naturel_liquefie.value,
            )
        }

        assert by_year[2024].quantite_kwh == 1255.3
        assert by_year[2025].quantite == 110.0
        assert by_year[2025].quantite_kwh is None
        assert by_year[2023].quantite_kwh == 0.0

    def test_year_total_is_prorated_by_the_allocation_rate(self):
        """GIVEN 1 200 kg of pellets (× 4,6) on a PDL attached at 70 %
        WHEN the year is aggregated
        THEN quantite_kwh = 1 200 × 4,6 × 0,7."""
        rows = [
            self._row(date(2025, 1, 1), 700.0, "kg"),
            self._row(date(2025, 9, 1), 500.0, "kg"),
        ]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows, self.TODAY, taux=70.0, type_energie=EnergyTypeEnum.pellets.value
            )
        }

        assert by_year[2025].quantite == 840.0
        assert by_year[2025].quantite_kwh == round(1200.0 * 4.6 * 0.7, 2)

    @staticmethod
    def _livraison(quantite: float, unit: str):
        now = datetime(2025, 1, 15, 10, 30, tzinfo=UTC)
        return SimpleNamespace(
            id=uuid4(),
            pdl_id=uuid4(),
            date_livraison=date(2025, 1, 15),
            quantite_livree=quantite,
            unit=unit,
            cout=None,
            stock_avant_livraison=None,
            source="manuelle",
            saisie_user_id=None,
            saisie_user_name=None,
            saisie_at=now,
            created_at=now,
            updated_at=now,
        )

    def test_row_response_carries_its_rate_and_kwh(self):
        """GIVEN a 1 000 L fioul delivery
        WHEN turned into a response
        THEN facteur_kwh is 9,97 and quantite_kwh 9 970."""
        item = to_response(
            self._livraison(1000.0, "litre"),
            type_energie=EnergyTypeEnum.fioul_domestique.value,
        )

        assert item.facteur_kwh == 9.97
        assert item.quantite_kwh == 9970.0
        assert item.quantite_livree == 1000.0

    def test_row_response_without_rate_leaves_both_fields_null(self):
        """GIVEN a GNL delivery in m³
        WHEN turned into a response
        THEN facteur_kwh and quantite_kwh are None."""
        item = to_response(
            self._livraison(10.0, "m3"),
            type_energie=EnergyTypeEnum.gaz_naturel_liquefie.value,
        )

        assert item.facteur_kwh is None
        assert item.quantite_kwh is None


class TestAjustementClimatique:
    """Deliveries are adjusted by the climatic factor of their delivery
    month, like the months of a network PDL: a delivery is a dated purchase,
    the factor of its month applies as is, peaks included."""

    TODAY = date(2026, 6, 12)
    _row = staticmethod(TestConversionKwh._row)
    _livraison = staticmethod(TestConversionKwh._livraison)

    @staticmethod
    def _index(**facteurs_par_periode):
        rows = {}
        for key, facteur in facteurs_par_periode.items():
            annee, mois = key.split("_")
            periode = (int(annee), None if mois == "an" else int(mois))
            rows[periode] = _facteur_row(periode[0], periode[1], facteur)
        return FacteurIndex(rows, None, None)

    def test_month_applies_its_factor_to_raw_and_kwh_sums(self):
        """GIVEN 2 000 kg of wood chips (× 2,7) and 3 000 kWh delivered in March 2025,
        whose factor is 1,2
        WHEN the month is aggregated at 100 %
        THEN quantite_ajustee is 5 000 × 1,2 and quantite_kwh_ajustee 8 400 × 1,2."""
        rows = [
            self._row(date(2025, 3, 3), 2000.0, "kg"),
            self._row(date(2025, 3, 20), 3000.0, "kwh"),
        ]

        (mars,) = agreger_par_mois(
            rows,
            100.0,
            facteurs=self._index(**{"2025_3": 1.2}),
            type_energie=EnergyTypeEnum.plaquettes_forestieres.value,
        )

        assert mars.quantite_ajustee == 6000.0
        assert mars.quantite_kwh_ajustee == 10080.0
        assert mars.ajustement.facteur == 1.2

    def test_month_without_factor_has_no_adjusted_value_and_says_why(self):
        """GIVEN a delivery in a month that has no factor row
        WHEN the month is aggregated
        THEN both adjusted values are None and the block says dju_indisponible."""
        rows = [self._row(date(2025, 3, 3), 1000.0, "litre")]

        (mars,) = agreger_par_mois(
            rows,
            100.0,
            facteurs=self._index(**{"2025_1": 1.2}),
            type_energie=EnergyTypeEnum.fioul_domestique.value,
        )

        assert mars.quantite_kwh == 9970.0
        assert mars.quantite_ajustee is None
        assert mars.quantite_kwh_ajustee is None
        assert mars.ajustement.motif_absence == AjustementAbsenceEnum.dju_indisponible

    def test_without_factor_index_the_adjusted_fields_stay_null(self):
        """GIVEN no factor index (PDL-level pure call)
        WHEN the month is aggregated
        THEN the adjusted fields and the block are None."""
        (mars,) = agreger_par_mois(
            [self._row(date(2025, 3, 3), 1000.0, "litre")],
            100.0,
            type_energie=EnergyTypeEnum.fioul_domestique.value,
        )

        assert mars.quantite_ajustee is None
        assert mars.quantite_kwh_ajustee is None
        assert mars.ajustement is None

    def test_year_sums_each_delivery_with_the_factor_of_its_month(self):
        """GIVEN 1 000 L of fioul in January 2025 (× 1,5) and 500 L in September (× 1,0),
        a 50 % allocation and an annual factor row
        WHEN the year is aggregated
        THEN quantite_ajustee is (1 500 + 500) × 0,5, quantite_kwh_ajustee the same
        in kWh (× 9,97) rounded once, and the block carries the annual factor."""
        rows = [
            self._row(date(2025, 1, 10), 1000.0, "litre"),
            self._row(date(2025, 9, 1), 500.0, "litre"),
        ]
        facteurs = self._index(**{"2025_1": 1.5, "2025_9": 1.0, "2025_an": 1.3})

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows,
                self.TODAY,
                taux=50.0,
                facteurs=facteurs,
                type_energie=EnergyTypeEnum.fioul_domestique.value,
            )
        }

        assert by_year[2025].quantite == 750.0
        assert by_year[2025].quantite_ajustee == 1000.0
        assert by_year[2025].quantite_kwh == 7477.5
        assert by_year[2025].quantite_kwh_ajustee == round(2000.0 * 9.97 * 0.5, 2)
        assert by_year[2025].ajustement.facteur == 1.3

    def test_year_without_delivery_is_an_adjusted_zero_on_an_adjustable_site(self):
        """GIVEN a fioul PDL delivered in 2025 only and an index without motif_absence
        WHEN the years are aggregated
        THEN 2024 carries 0.0 adjusted values like its raw ones, never None,
        even though no factor row exists for 2024."""
        rows = [self._row(date(2025, 1, 10), 1000.0, "litre")]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows,
                self.TODAY,
                facteurs=self._index(**{"2025_1": 1.5}),
                type_energie=EnergyTypeEnum.fioul_domestique.value,
            )
        }

        assert (by_year[2024].quantite, by_year[2024].quantite_kwh) == (0.0, 0.0)
        assert by_year[2024].quantite_ajustee == 0.0
        assert by_year[2024].quantite_kwh_ajustee == 0.0
        assert by_year[2024].nombre_livraisons == 0

    def test_year_without_delivery_stays_null_when_the_site_cannot_be_adjusted(self):
        """GIVEN an index carrying a site-level motif_absence (no weather station)
        WHEN the years are aggregated
        THEN an empty year keeps None adjusted values like every other period."""
        facteurs = FacteurIndex({}, None, AjustementAbsenceEnum.site_sans_station)

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                [self._row(date(2025, 1, 10), 1000.0, "litre")],
                self.TODAY,
                facteurs=facteurs,
                type_energie=EnergyTypeEnum.fioul_domestique.value,
            )
        }

        assert by_year[2024].quantite_ajustee is None
        assert by_year[2024].quantite_kwh_ajustee is None
        assert by_year[2025].quantite_ajustee is None

    def test_year_is_null_as_soon_as_one_delivery_month_has_no_factor(self):
        """GIVEN two deliveries of which one falls in a month without factor
        WHEN the year is aggregated
        THEN the adjusted values are None while quantite_kwh stays computed."""
        rows = [
            self._row(date(2025, 1, 10), 1000.0, "litre"),
            self._row(date(2025, 9, 1), 500.0, "litre"),
        ]

        by_year = {
            a.annee: a
            for a in agreger_par_annee(
                rows,
                self.TODAY,
                facteurs=self._index(**{"2025_1": 1.5}),
                type_energie=EnergyTypeEnum.fioul_domestique.value,
            )
        }

        assert by_year[2025].quantite_kwh == 14955.0
        assert by_year[2025].quantite_ajustee is None
        assert by_year[2025].quantite_kwh_ajustee is None

    def test_row_response_is_adjusted_by_its_delivery_month(self):
        """GIVEN a 1 000 L fioul delivery on 2025-01-15 and a January factor of 1,1884
        WHEN turned into a response
        THEN quantite_ajustee is 1 188,4 and quantite_kwh_ajustee 9 970 × 1,1884."""
        item = to_response(
            self._livraison(1000.0, "litre"),
            self._index(**{"2025_1": 1.1884}),
            type_energie=EnergyTypeEnum.fioul_domestique.value,
        )

        assert item.quantite_ajustee == 1188.4
        assert item.quantite_kwh_ajustee == round(9970.0 * 1.1884, 2)
        assert item.ajustement.facteur == 1.1884

    def test_row_response_without_rate_has_no_adjusted_kwh(self):
        """GIVEN a GNL delivery in m³ (no conversion rate) with a factor
        WHEN turned into a response
        THEN the raw adjusted value exists but the kWh one is None."""
        item = to_response(
            self._livraison(10.0, "m3"),
            self._index(**{"2025_1": 1.1}),
            type_energie=EnergyTypeEnum.gaz_naturel_liquefie.value,
        )

        assert item.quantite_ajustee == 11.0
        assert item.quantite_kwh_ajustee is None
