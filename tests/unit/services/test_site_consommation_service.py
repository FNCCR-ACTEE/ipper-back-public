"""Unit tests for the grouped site consumption service (Python assembly)."""

from collections import namedtuple
from datetime import date
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.enums.agregation_annuelle_statut import (
    ConsommationAgregationStatutEnum,
    LivraisonAgregationStatutEnum,
)
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.pdl_class import PDLClassEnum
from app.schemas.pdl_agregation import (
    ConsommationAgregationAnnuelleSchema,
    LivraisonAgregationAnnuelleSchema,
)
from app.schemas.site_consommation import (
    PDLHorsReseauConsommationsResponse,
    PDLReseauConsommationsResponse,
)
from app.services import ajustement_climatique as ajustement_service
from app.services.ajustement_climatique import FacteurIndex
from app.services.site_consommation import get_consommations_by_site, totaux_annuels


_PDLRow = namedtuple(
    "_PDLRow",
    "id pdl_identifier type_energie energy_class unit taux source",
    defaults=("utilisateur",),
)
TODAY = date(2026, 6, 12)


def _elec_row(pdl_id, taux, identifier="PRM1"):
    return _PDLRow(
        pdl_id,
        identifier,
        EnergyTypeEnum.electricite,
        PDLClassEnum.electricite,
        "kwh",
        taux,
    )


def _fioul_row(pdl_id, taux, identifier="FIOUL1"):
    return _PDLRow(
        pdl_id,
        identifier,
        EnergyTypeEnum.fioul_domestique,
        PDLClassEnum.hors_reseau,
        "litre",
        taux,
    )


def _conso(pdl_id, annee, mois, consommation=100.0):
    row = MagicMock()
    row.periodicite = "mensuelle"
    row.pdl_id = pdl_id
    row.annee = annee
    row.mois = mois
    row.consommation = consommation
    row.consommation_api = None
    row.source_retenue = None
    return row


def _livraison(pdl_id, jour: date, quantite=1000.0, cout=None):
    row = MagicMock()
    row.pdl_id = pdl_id
    row.date_livraison = jour
    row.quantite_livree = quantite
    row.cout = cout
    return row


def _mock_db(pdl_rows, conso_rows=(), livraison_rows=()):
    """Queue the results in the order the service issues its queries."""
    pdl_result = MagicMock()
    pdl_result.all.return_value = list(pdl_rows)
    results = [pdl_result]
    if any(r.energy_class != PDLClassEnum.hors_reseau for r in pdl_rows):
        conso_result = MagicMock()
        conso_result.scalars.return_value = list(conso_rows)
        results.append(conso_result)
    if any(r.energy_class == PDLClassEnum.hors_reseau for r in pdl_rows):
        livraison_result = MagicMock()
        livraison_result.scalars.return_value = list(livraison_rows)
        results.append(livraison_result)
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=results)
    return db


@pytest.fixture(autouse=True)
def _sans_ajustement_climatique(monkeypatch):
    """GIVEN views tested with a mocked database, the climatic factors are
    neutralised: the adjustment has its own tests."""
    absent = FacteurIndex({}, None, AjustementAbsenceEnum.site_sans_station)

    async def _facteurs(db, _id):
        return absent

    monkeypatch.setattr(ajustement_service, "facteurs_du_site", _facteurs)
    monkeypatch.setattr(ajustement_service, "facteurs_du_pdl", _facteurs)


class TestGetConsommationsBySite:
    """Tests for get_consommations_by_site."""

    @pytest.mark.asyncio
    async def test_no_pdl_returns_empty_with_a_single_query(self):
        db = _mock_db([])

        assert await get_consommations_by_site(db, uuid4(), today=TODAY) == []
        assert db.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_only_network_pdls_skip_the_delivery_query(self):
        pdl_id = uuid4()
        db = _mock_db([_elec_row(pdl_id, 100.0)], conso_rows=[_conso(pdl_id, 2025, 1)])

        items = await get_consommations_by_site(db, uuid4(), today=TODAY)

        assert db.execute.await_count == 2
        assert isinstance(items[0], PDLReseauConsommationsResponse)

    @pytest.mark.asyncio
    async def test_only_off_network_pdls_skip_the_consumption_query(self):
        pdl_id = uuid4()
        db = _mock_db(
            [_fioul_row(pdl_id, 100.0)],
            livraison_rows=[_livraison(pdl_id, date(2025, 1, 15))],
        )

        items = await get_consommations_by_site(db, uuid4(), today=TODAY)

        assert db.execute.await_count == 2
        assert isinstance(items[0], PDLHorsReseauConsommationsResponse)

    @pytest.mark.asyncio
    async def test_fuel_only_site_loads_the_factors_and_adjusts_its_deliveries(
        self, monkeypatch
    ):
        """GIVEN a site whose only PDL is a fioul one, delivered in January 2025,
        and site factors holding 1,2 for that month
        WHEN the grouped view is built
        THEN the factors are loaded although no network PDL exists, and the
        delivery month carries quantite_ajustee and quantite_kwh_ajustee."""
        janvier = MagicMock(annee=2025, mois=1, facteur=1.2, est_complet=True)
        index = FacteurIndex({(2025, 1): janvier}, None, None)
        charges: list = []

        async def _facteurs(db, site_id):
            charges.append(site_id)
            return index

        monkeypatch.setattr(ajustement_service, "facteurs_du_site", _facteurs)
        pdl_id, site_id = uuid4(), uuid4()
        livraison = _livraison(pdl_id, date(2025, 1, 15), 1000.0)
        livraison.unit = "litre"
        db = _mock_db([_fioul_row(pdl_id, 100.0)], livraison_rows=[livraison])

        (fioul,) = await get_consommations_by_site(db, site_id, today=TODAY)

        assert charges == [site_id]
        (mois,) = fioul.mensuelles
        assert (mois.quantite_ajustee, mois.quantite_kwh_ajustee) == (
            1200.0,
            round(9970.0 * 1.2, 2),
        )
        assert mois.ajustement.facteur == 1.2

    @pytest.mark.asyncio
    async def test_mixed_site_prorates_each_pdl_with_its_own_rate(self):
        elec_id, fioul_id = uuid4(), uuid4()
        db = _mock_db(
            [_elec_row(elec_id, 70.0), _fioul_row(fioul_id, 50.0)],
            conso_rows=[
                _conso(elec_id, 2024, 1, 1000.0),
                _conso(elec_id, 2024, 2, 234.56),
            ],
            livraison_rows=[
                _livraison(fioul_id, date(2024, 3, 10), 1000.0, cout=600.0),
                _livraison(fioul_id, date(2024, 3, 25), 234.56, cout=400.0),
            ],
        )

        items = await get_consommations_by_site(db, uuid4(), today=TODAY)

        assert db.execute.await_count == 3
        elec, fioul = items
        assert isinstance(elec, PDLReseauConsommationsResponse)
        assert elec.energy_class == PDLClassEnum.electricite
        assert elec.taux_affectation == 70.0
        assert [(m.annee, m.mois, m.quantite, m.statut) for m in elec.mensuelles] == [
            (2024, 1, 700.0, ConsommationStatutEnum.manuelle),
            (2024, 2, 164.19, ConsommationStatutEnum.manuelle),
        ]
        annee_2024 = {a.annee: a for a in elec.annuelles}[2024]
        assert annee_2024.quantite == 864.19
        assert annee_2024.statut == ConsommationAgregationStatutEnum.donnee_manquante

        assert isinstance(fioul, PDLHorsReseauConsommationsResponse)
        assert fioul.energy_class == PDLClassEnum.hors_reseau
        assert fioul.taux_affectation == 50.0
        assert [
            (m.annee, m.mois, m.quantite, m.cout, m.nombre_livraisons)
            for m in fioul.mensuelles
        ] == [(2024, 3, 617.28, 500.0, 2)]
        annee_2024 = {a.annee: a for a in fioul.annuelles}[2024]
        assert annee_2024.quantite == 617.28
        assert annee_2024.statut == LivraisonAgregationStatutEnum.renseignee
        assert annee_2024.nombre_livraisons == 2

    @pytest.mark.asyncio
    async def test_annee_filters_monthly_views_only(self):
        elec_id, fioul_id = uuid4(), uuid4()
        db = _mock_db(
            [_elec_row(elec_id, 100.0), _fioul_row(fioul_id, 100.0)],
            conso_rows=[_conso(elec_id, 2024, 1), _conso(elec_id, 2025, 1)],
            livraison_rows=[
                _livraison(fioul_id, date(2024, 3, 10)),
                _livraison(fioul_id, date(2025, 6, 1)),
            ],
        )

        elec, fioul = await get_consommations_by_site(
            db, uuid4(), annee=2025, today=TODAY
        )

        assert [(m.annee, m.mois) for m in elec.mensuelles] == [(2025, 1)]
        assert [(m.annee, m.mois) for m in fioul.mensuelles] == [(2025, 6)]
        assert [a.annee for a in elec.annuelles] == [2021, 2022, 2023, 2024, 2025, 2026]
        assert {a.annee: a.quantite for a in elec.annuelles}[2024] == 100.0
        assert {a.annee: a.quantite for a in fioul.annuelles}[2024] == 1000.0

    @pytest.mark.asyncio
    async def test_pdl_order_of_the_query_is_preserved(self):
        ids = [uuid4() for _ in range(3)]
        db = _mock_db(
            [
                _elec_row(ids[0], 100.0, "PRM1"),
                _fioul_row(ids[1], 100.0, "FIOUL1"),
                _elec_row(ids[2], 100.0, "PRM2"),
            ]
        )

        items = await get_consommations_by_site(db, uuid4(), today=TODAY)

        assert [i.pdl_identifier for i in items] == ["PRM1", "FIOUL1", "PRM2"]
        assert [i.mensuelles for i in items] == [[], [], []]


class TestQuantiteKwhBySite:
    """The grouped site view carries quantite_kwh on both item kinds, each
    PDL converted with its own energy and unit."""

    @pytest.mark.asyncio
    async def test_each_pdl_is_converted_with_its_own_rate(self):
        """GIVEN a site with an electricity PDL (× 1) and a fioul PDL in litres (× 9,97)
        WHEN the grouped view is built
        THEN each monthly and annual line carries its kWh of final energy."""
        elec_id, fioul_id = uuid4(), uuid4()
        livraison = _livraison(fioul_id, date(2024, 3, 10), 1000.0)
        livraison.unit = "litre"
        db = _mock_db(
            [_elec_row(elec_id, 100.0), _fioul_row(fioul_id, 50.0)],
            conso_rows=[_conso(elec_id, 2024, 1, 1000.0)],
            livraison_rows=[livraison],
        )

        elec, fioul = await get_consommations_by_site(db, uuid4(), today=TODAY)

        assert [(m.quantite, m.quantite_kwh) for m in elec.mensuelles] == [
            (1000.0, 1000.0)
        ]
        assert {a.annee: a.quantite_kwh for a in elec.annuelles}[2024] == 1000.0
        assert [(m.quantite, m.quantite_kwh) for m in fioul.mensuelles] == [
            (500.0, 4985.0)
        ]
        assert {a.annee: a.quantite_kwh for a in fioul.annuelles}[2024] == 4985.0


class TestTotauxAnnuels:
    """Pure composition of the grouped view into one total per year."""

    @staticmethod
    def _annee_conso(annee, kwh, kwh_ajustee=None, statut="renseignee"):
        return ConsommationAgregationAnnuelleSchema(
            annee=annee,
            quantite=0.0,
            quantite_kwh=kwh,
            quantite_kwh_ajustee=kwh_ajustee,
            statut=ConsommationAgregationStatutEnum(statut),
        )

    @staticmethod
    def _annee_livraison(annee, kwh, kwh_ajustee=None, nombre_livraisons=1):
        return LivraisonAgregationAnnuelleSchema(
            annee=annee,
            quantite=0.0,
            quantite_kwh=kwh,
            quantite_kwh_ajustee=kwh_ajustee,
            statut=(
                LivraisonAgregationStatutEnum.renseignee
                if nombre_livraisons
                else LivraisonAgregationStatutEnum.aucune_livraison
            ),
            nombre_livraisons=nombre_livraisons,
        )

    @staticmethod
    def _reseau(type_energie, energy_class, annuelles):
        return PDLReseauConsommationsResponse(
            pdl_id=uuid4(),
            pdl_identifier="PRM",
            type_energie=type_energie,
            energy_class=energy_class,
            unit="kwh",
            taux_affectation=100.0,
            mensuelles=[],
            annuelles=annuelles,
        )

    @staticmethod
    def _hors_reseau(type_energie, unit, annuelles):
        return PDLHorsReseauConsommationsResponse(
            pdl_id=uuid4(),
            pdl_identifier="PDL",
            type_energie=type_energie,
            energy_class=PDLClassEnum.hors_reseau,
            unit=unit,
            taux_affectation=100.0,
            mensuelles=[],
            annuelles=annuelles,
        )

    def test_sums_every_energy_per_year_with_the_detail(self):
        """GIVEN two electricity PDLs, one gas PDL and one fioul PDL with 2024 values
        WHEN the totals are composed
        THEN the year sums the four, par_energie groups them with their PDL count."""
        items = [
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 1000.0, 1100.0)],
            ),
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 500.0, 550.0)],
            ),
            self._reseau(
                EnergyTypeEnum.gaz_naturel,
                PDLClassEnum.gaz_naturel,
                [self._annee_conso(2024, 900.0, 990.0)],
            ),
            self._hors_reseau(
                EnergyTypeEnum.fioul_domestique,
                "litre",
                [self._annee_livraison(2024, 9970.0, 10967.0)],
            ),
        ]

        (total,) = totaux_annuels(items)

        assert total.annee == 2024
        assert total.quantite_kwh == 12370.0
        assert total.quantite_kwh_ajustee == 13607.0
        assert total.complet is True
        assert [
            (e.type_energie, e.nombre_pdl, e.quantite_kwh) for e in total.par_energie
        ] == [
            (EnergyTypeEnum.electricite, 2, 1500.0),
            (EnergyTypeEnum.gaz_naturel, 1, 900.0),
            (EnergyTypeEnum.fioul_domestique, 1, 9970.0),
        ]

    def test_unconvertible_pdl_makes_the_year_incomplete_but_keeps_the_total(self):
        """GIVEN an electricity PDL and a GNL PDL in m³ (no rate)
        WHEN the totals are composed
        THEN the total covers the electricity, complet is False and the GNL
        energy is null."""
        items = [
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 1000.0, 1100.0)],
            ),
            self._hors_reseau(
                EnergyTypeEnum.gaz_naturel_liquefie,
                "m3",
                [self._annee_livraison(2024, None, None)],
            ),
        ]

        (total,) = totaux_annuels(items)

        assert total.quantite_kwh == 1000.0
        assert total.quantite_kwh_ajustee is None
        assert total.complet is False
        gnl = total.par_energie[1]
        assert (gnl.quantite_kwh, gnl.quantite_kwh_ajustee, gnl.nombre_pdl) == (
            None,
            None,
            1,
        )

    def test_missing_data_or_conflict_year_is_incomplete(self):
        """GIVEN a gas PDL whose 2024 is donnee_manquante and 2025 in conflit
        WHEN the totals are composed
        THEN both years are incomplete while their totals are summed."""
        items = [
            self._reseau(
                EnergyTypeEnum.gaz_naturel,
                PDLClassEnum.gaz_naturel,
                [
                    self._annee_conso(2024, 900.0, statut="donnee_manquante"),
                    self._annee_conso(2025, 450.0, statut="conflit"),
                ],
            )
        ]

        by_year = {t.annee: t for t in totaux_annuels(items)}

        assert by_year[2024].quantite_kwh == 900.0
        assert by_year[2024].complet is False
        assert by_year[2025].complet is False

    def test_adjusted_total_is_null_as_soon_as_one_pdl_has_none(self):
        """GIVEN two PDLs of which one has no adjusted value on the year
        WHEN the totals are composed
        THEN the raw total is summed and the adjusted one is None."""
        items = [
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 1000.0, 1100.0)],
            ),
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 500.0, None)],
            ),
        ]

        (total,) = totaux_annuels(items)

        assert total.quantite_kwh == 1500.0
        assert total.quantite_kwh_ajustee is None
        assert total.complet is True
        assert total.par_energie[0].quantite_kwh_ajustee is None

    def test_year_without_delivery_keeps_the_adjusted_total_of_the_site(self):
        """GIVEN an electricity PDL adjusted on 2024 and a fioul PDL without
        delivery that year (adjusted zero, as the delivery service exposes it)
        WHEN the totals are composed
        THEN the adjusted total equals the electricity one and the year is complete."""
        items = [
            self._reseau(
                EnergyTypeEnum.electricite,
                PDLClassEnum.electricite,
                [self._annee_conso(2024, 1000.0, 1100.0)],
            ),
            self._hors_reseau(
                EnergyTypeEnum.fioul_domestique,
                "litre",
                [self._annee_livraison(2024, 0.0, 0.0, nombre_livraisons=0)],
            ),
        ]

        (total,) = totaux_annuels(items)

        assert total.quantite_kwh == 1000.0
        assert total.quantite_kwh_ajustee == 1100.0
        assert total.complet is True
        fioul = next(
            e
            for e in total.par_energie
            if e.type_energie == EnergyTypeEnum.fioul_domestique
        )
        assert (fioul.quantite_kwh, fioul.quantite_kwh_ajustee) == (0.0, 0.0)

    def test_all_pdls_unconvertible_gives_a_null_total(self):
        """GIVEN only a GNL PDL in m³
        WHEN the totals are composed
        THEN the total itself is None, not 0."""
        items = [
            self._hors_reseau(
                EnergyTypeEnum.gaz_naturel_liquefie,
                "m3",
                [self._annee_livraison(2024, None)],
            )
        ]

        (total,) = totaux_annuels(items)

        assert total.quantite_kwh is None
        assert total.complet is False

    def test_without_pdl_there_is_no_total(self):
        """GIVEN a site without attached PDL
        WHEN the totals are composed
        THEN the list is empty."""
        assert totaux_annuels([]) == []
