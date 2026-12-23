"""Unit tests for the pure parts of the climatic adjustment service and the
exposure of the factors in the consumption views."""

from datetime import date
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.enums.agregation_annuelle_statut import ConsommationAgregationStatutEnum
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.schemas.ajustement_climatique import SiteNonAjusteSchema
from app.services import consommation_pdl as _consommation_pdl_service
from app.services.ajustement_climatique import (
    FacteurIndex,
    PartsSurface,
    periode_de,
    surface_parts,
)


# The views are exercised on an electricity PDL (rate 1): the kWh conversion
# has its own tests, these ones only look at the climatic adjustment.
_ELECTRICITE = {"type_energie": "electricite", "unit": "kwh"}


def proratiser_mois(*args, **kwargs):
    return _consommation_pdl_service.proratiser_mois(*args, **_ELECTRICITE, **kwargs)


def agreger_par_annee(*args, **kwargs):
    return _consommation_pdl_service.agreger_par_annee(*args, **_ELECTRICITE, **kwargs)


def _batiment(plancher, chauffee=None, refroidie=None, est_chauffe_refroidi=True):
    batiment = MagicMock()
    batiment.surface_plancher = plancher
    batiment.surface_chauffee = chauffee
    batiment.surface_refroidie = refroidie
    batiment.est_chauffe_refroidi = est_chauffe_refroidi
    return batiment


def _facteur_row(annee, mois, facteur, est_complet=True, methode="calcul_dju"):
    row = MagicMock()
    row.annee = annee
    row.mois = mois
    row.facteur = facteur
    row.est_complet = est_complet
    row.methode = methode
    row.djch_reel = 160.0
    row.djch_normale = 200.0
    row.djfr_reel = 0.0
    row.djfr_normale = 5.0
    return row


def _conso(annee, mois, consommation, periodicite="mensuelle"):
    row = MagicMock()
    row.annee = annee
    row.mois = mois
    row.consommation = consommation
    row.consommation_api = None
    row.source_retenue = None
    row.periodicite = periodicite
    return row


class TestSurfaceParts:
    def test_known_surfaces_give_the_shares(self):
        """GIVEN two buildings, one half heated and fully cooled
        WHEN the shares are computed
        THEN heated and cooled areas are summed over the floor area."""
        parts = surface_parts(
            [
                _batiment(100.0, chauffee=50.0, refroidie=100.0),
                _batiment(100.0, chauffee=100.0),
            ]
        )
        assert parts.chauffee == pytest.approx(0.75)
        assert parts.refroidie == pytest.approx(1.0)

    def test_missing_heated_surface_follows_the_heated_flag(self):
        """GIVEN buildings without a heated surface
        WHEN the shares are computed
        THEN a heated or unknown building counts its whole floor area, an
        unheated one 0, and the shares are approximate (no heated surface was
        declared)."""
        parts = surface_parts(
            [
                _batiment(100.0, est_chauffe_refroidi=True),
                _batiment(100.0, est_chauffe_refroidi=False),
                _batiment(100.0, est_chauffe_refroidi=None),
            ]
        )
        assert parts.chauffee == pytest.approx(2 / 3, abs=1e-4)
        assert parts.refroidie == pytest.approx(2 / 3, abs=1e-4)
        assert parts.est_approximative is True

    def test_declared_surfaces_are_not_approximate(self):
        """GIVEN buildings whose heated surface is declared or that are
        declared unheated
        WHEN the shares are computed
        THEN they are not approximate, even with an unknown flag behind a
        declared heated surface."""
        parts = surface_parts(
            [
                _batiment(100.0, chauffee=20.0, est_chauffe_refroidi=None),
                _batiment(100.0, chauffee=100.0, est_chauffe_refroidi=True),
                _batiment(100.0, est_chauffe_refroidi=False),
            ]
        )
        assert parts.chauffee == pytest.approx(0.4)
        assert parts.est_approximative is False

    def test_heated_flag_without_surface_is_approximate(self):
        """GIVEN a building declared heated without a heated surface
        WHEN the shares are computed
        THEN its whole floor area counts and the shares are approximate."""
        parts = surface_parts([_batiment(100.0, est_chauffe_refroidi=True)])
        assert parts.chauffee == parts.refroidie == 1.0
        assert parts.est_approximative is True

    def test_all_buildings_declared_unheated_give_no_share(self):
        """GIVEN buildings all declared unheated, with or without a floor area
        WHEN the shares are computed
        THEN both shares are 0 (the site is out of the adjustment), even when
        no floor area is known, and they are not approximate."""
        parts = surface_parts(
            [
                _batiment(None, est_chauffe_refroidi=False),
                _batiment(100.0, est_chauffe_refroidi=False),
            ]
        )
        assert parts == PartsSurface(0.0, 0.0)
        assert surface_parts([_batiment(None, est_chauffe_refroidi=False)]) == (
            PartsSurface(0.0, 0.0)
        )

    def test_an_unheated_building_without_floor_area_does_not_exclude_the_others(
        self,
    ):
        """GIVEN an unheated building without a floor area next to a heated one
        WHEN the shares are computed
        THEN only the known floor area counts, as before."""
        parts = surface_parts(
            [
                _batiment(None, est_chauffe_refroidi=False),
                _batiment(100.0, est_chauffe_refroidi=True),
            ]
        )
        assert parts.chauffee == 1.0
        assert parts.est_approximative is True

    def test_a_building_without_floor_area_makes_the_shares_approximate(self):
        """GIVEN a building with declared surfaces next to one without a floor area
        WHEN the shares are computed
        THEN they rest on the known floor area alone and are flagged approximate."""
        parts = surface_parts(
            [
                _batiment(200.0, chauffee=100.0),
                _batiment(None, est_chauffe_refroidi=True),
            ]
        )
        assert parts.chauffee == pytest.approx(0.5)
        assert parts.est_approximative is True

    def test_cooled_defaults_to_heated(self):
        """GIVEN a building with a heated surface and no cooled surface
        WHEN the shares are computed
        THEN the cooled share equals the heated one."""
        parts = surface_parts([_batiment(200.0, chauffee=80.0)])
        assert parts.refroidie == parts.chauffee == pytest.approx(0.4)

    def test_no_floor_area_means_the_whole_site_approximately(self):
        """GIVEN no building with a floor area
        WHEN the shares are computed
        THEN both shares are 1 and flagged approximate."""
        assert surface_parts([_batiment(None, chauffee=50.0)]) == surface_parts([])
        assert surface_parts([]).chauffee == 1.0
        assert surface_parts([]).est_approximative is True


class TestPeriodeDe:
    def test_monthly_row_is_its_month(self):
        assert periode_de(2024, 3, "mensuelle") == (2024, 3)

    def test_yearly_total_is_the_year(self):
        """GIVEN an imported yearly total stored on January
        WHEN its period is derived
        THEN it is the whole year, never January."""
        assert periode_de(2024, 1, "annuelle") == (2024, None)


class TestFacteurIndex:
    def test_complete_period_applies_the_factor(self):
        """GIVEN a complete factor row
        WHEN a value is adjusted
        THEN it is multiplied and the block carries the factor."""
        index = FacteurIndex({(2024, 1): _facteur_row(2024, 1, 1.1)}, None, None)
        assert index.appliquer(100.0, (2024, 1)) == 110.0
        assert index.ajustement((2024, 1)).facteur == 1.1
        assert index.ajustement((2024, 1)).est_approximatif is False

    def test_approximate_shares_are_told_with_the_factor(self):
        """GIVEN an index whose shares rest on an unknown heated flag
        WHEN the block of a period is built, with or without a row
        THEN the flag travels with the factor and stays null without one."""
        rows = {
            (2024, 1): _facteur_row(2024, 1, 1.1),
            (2024, 2): _facteur_row(2024, 2, 1.0, est_complet=False),
        }
        index = FacteurIndex(rows, None, None, est_approximatif=True)
        assert index.ajustement((2024, 1)).est_approximatif is True
        assert index.ajustement((2024, 2)).est_approximatif is True
        assert index.ajustement((2024, 3)).est_approximatif is None

    def test_an_imported_factor_is_never_approximate(self):
        """GIVEN an index flagged approximate holding an imported Operat row
        WHEN the block of that period is built
        THEN the flag is false: the factor was not estimated from the surfaces."""
        index = FacteurIndex(
            {(2024, None): _facteur_row(2024, None, 1.5, methode="operat_import")},
            None,
            None,
            est_approximatif=True,
        )
        assert index.ajustement((2024, None)).facteur == 1.5
        assert index.ajustement((2024, None)).est_approximatif is False

    def test_block_carries_the_degree_days_of_the_row(self):
        """GIVEN a factor row, complete or not
        WHEN its block is built
        THEN the actual and normal degree-days of the period are exposed,
        and a period without row exposes none."""
        index = FacteurIndex(
            {
                (2024, 1): _facteur_row(2024, 1, 1.1),
                (2026, 10): _facteur_row(2026, 10, 1.3, est_complet=False),
            },
            None,
            None,
        )
        complet = index.ajustement((2024, 1))
        assert (complet.dju_chauffage_reel, complet.dju_chauffage_normale) == (
            160.0,
            200.0,
        )
        assert complet.dju_refroidissement_normale == 5.0
        assert index.ajustement((2026, 10)).dju_chauffage_reel == 160.0
        assert index.ajustement((2025, 1)).dju_chauffage_reel is None

    def test_incomplete_period_has_no_value_and_says_why(self):
        """GIVEN an incomplete factor row
        WHEN a value is adjusted
        THEN nothing is applied and the reason is periode_incomplete."""
        index = FacteurIndex(
            {(2026, 10): _facteur_row(2026, 10, 1.3, est_complet=False)}, None, None
        )
        assert index.appliquer(100.0, (2026, 10)) is None
        assert (
            index.ajustement((2026, 10)).motif_absence
            == AjustementAbsenceEnum.periode_incomplete
        )

    def test_missing_period_and_site_reason(self):
        """GIVEN no row for a period, or a site-level reason
        WHEN the block is built
        THEN the reason is dju_indisponible, or the site's one."""
        assert (
            FacteurIndex({}, None, None).ajustement((2024, 1)).motif_absence
            == AjustementAbsenceEnum.dju_indisponible
        )
        index = FacteurIndex({}, None, AjustementAbsenceEnum.usage_sans_categorie)
        assert index.ajustement((2024, 1)).motif_absence == (
            AjustementAbsenceEnum.usage_sans_categorie
        )
        assert index.appliquer(100.0, (2024, 1)) is None

    def test_without_pending_refresh_the_block_says_so(self):
        """GIVEN an index of a site with no refresh pending
        WHEN a block is built, with or without a factor
        THEN recalcul_en_cours is false and the reasons are untouched."""
        index = FacteurIndex({(2024, 1): _facteur_row(2024, 1, 1.1)}, None, None)
        assert index.ajustement((2024, 1)).recalcul_en_cours is False
        assert index.ajustement((2024, 2)).recalcul_en_cours is False
        assert index.ajustement((2024, 2)).motif_absence == (
            AjustementAbsenceEnum.dju_indisponible
        )

    def test_pending_refresh_replaces_a_stale_reason(self):
        """GIVEN a site reason, a missing row and an incomplete row, with a
        refresh pending
        WHEN their blocks are built
        THEN each says recalcul_en_cours instead of the reason, the incomplete
        row keeps its degree-days, and the flag is set."""
        site = FacteurIndex(
            {}, None, AjustementAbsenceEnum.site_sans_station, recalcul_en_cours=True
        )
        assert site.ajustement((2024, 1)).motif_absence == (
            AjustementAbsenceEnum.recalcul_en_cours
        )
        assert site.ajustement((2024, 1)).recalcul_en_cours is True
        rows = FacteurIndex(
            {(2024, 2): _facteur_row(2024, 2, 1.0, est_complet=False)},
            None,
            None,
            recalcul_en_cours=True,
        )
        assert rows.ajustement((2024, 1)).motif_absence == (
            AjustementAbsenceEnum.recalcul_en_cours
        )
        incomplet = rows.ajustement((2024, 2))
        assert incomplet.motif_absence == AjustementAbsenceEnum.recalcul_en_cours
        assert incomplet.est_complet is False
        assert incomplet.dju_chauffage_reel == 160.0

    def test_pending_refresh_keeps_a_known_factor(self):
        """GIVEN a complete factor row with a refresh pending
        WHEN a value is adjusted
        THEN the stale factor is still applied and only the flag warns."""
        index = FacteurIndex(
            {(2024, 1): _facteur_row(2024, 1, 1.1)}, None, None, recalcul_en_cours=True
        )
        assert index.appliquer(100.0, (2024, 1)) == 110.0
        bloc = index.ajustement((2024, 1))
        assert (bloc.facteur, bloc.motif_absence, bloc.recalcul_en_cours) == (
            1.1,
            None,
            True,
        )

    def test_shared_pdl_parts_travel_with_every_block(self):
        """GIVEN an index of a shared PDL whose 40 % site is not adjusted
        WHEN blocks are built, with or without a factor
        THEN the adjusted share and the site list are served on each, while a
        site index leaves them null."""
        cultuel = SiteNonAjusteSchema(
            site_id=uuid4(),
            nom="Église",
            taux=0.4,
            motif_absence=AjustementAbsenceEnum.usage_sans_categorie,
        )
        index = FacteurIndex(
            {(2024, 1): _facteur_row(2024, 1, 1.1)},
            None,
            None,
            part_ajustee=0.6,
            sites_non_ajustes=[cultuel],
        )
        assert index.ajustement((2024, 1)).part_ajustee == 0.6
        assert index.ajustement((2024, 2)).sites_non_ajustes == [cultuel]
        site = FacteurIndex({(2024, 1): _facteur_row(2024, 1, 1.1)}, None, None)
        assert site.ajustement((2024, 1)).part_ajustee is None
        assert site.ajustement((2024, 1)).sites_non_ajustes is None


class TestViewsWithFacteurs:
    def test_monthly_view_carries_the_adjusted_value(self):
        """GIVEN a prorated month and a factor for it
        WHEN the monthly view is built
        THEN the adjusted value is the prorated quantity × factor."""
        index = FacteurIndex({(2024, 1): _facteur_row(2024, 1, 1.2)}, None, None)
        [item] = proratiser_mois([_conso(2024, 1, 1000.0)], 50.0, facteurs=index)
        assert item.quantite == 500.0
        assert item.consommation_ajustee == 600.0
        assert item.ajustement.facteur == 1.2

    def test_annual_view_sums_adjusted_months(self):
        """GIVEN two resolved months with factors
        WHEN the annual view is built
        THEN the adjusted total is the sum of the adjusted months, prorated."""
        index = FacteurIndex(
            {
                (2024, 1): _facteur_row(2024, 1, 1.5),
                (2024, 2): _facteur_row(2024, 2, 1.0),
                (2024, None): _facteur_row(2024, None, 1.2),
            },
            None,
            None,
        )
        [annee_2024] = [
            a
            for a in agreger_par_annee(
                [_conso(2024, 1, 100.0), _conso(2024, 2, 100.0)],
                date(2024, 12, 31),
                taux=50.0,
                facteurs=index,
            )
            if a.annee == 2024
        ]
        assert annee_2024.quantite == 100.0
        assert annee_2024.quantite_ajustee == 125.0
        assert annee_2024.ajustement.facteur == 1.2

    def test_a_month_without_factor_voids_the_annual_adjusted_total(self):
        """GIVEN a year where one resolved month has no factor
        WHEN the annual view is built
        THEN the adjusted total is null while the raw total stays."""
        index = FacteurIndex({(2024, 1): _facteur_row(2024, 1, 1.5)}, None, None)
        [annee_2024] = [
            a
            for a in agreger_par_annee(
                [_conso(2024, 1, 100.0), _conso(2024, 2, 100.0)],
                date(2024, 12, 31),
                facteurs=index,
            )
            if a.annee == 2024
        ]
        assert annee_2024.quantite == 200.0
        assert annee_2024.quantite_ajustee is None

    def test_yearly_total_uses_the_annual_factor(self):
        """GIVEN an imported yearly total stored on January
        WHEN the annual view is built
        THEN the annual factor applies, not January's."""
        index = FacteurIndex(
            {
                (2024, 1): _facteur_row(2024, 1, 2.0),
                (2024, None): _facteur_row(2024, None, 1.1),
            },
            None,
            None,
        )
        [annee_2024] = [
            a
            for a in agreger_par_annee(
                [_conso(2024, 1, 1000.0, periodicite="annuelle")],
                date(2024, 12, 31),
                facteurs=index,
            )
            if a.annee == 2024
        ]
        assert annee_2024.quantite_ajustee == 1100.0

    def test_without_index_nothing_is_exposed(self):
        """GIVEN no factor index
        WHEN the views are built
        THEN the adjusted fields stay null."""
        [item] = proratiser_mois([_conso(2024, 1, 1000.0)], 100.0)
        assert item.consommation_ajustee is None and item.ajustement is None
        [annee_2024] = [
            a
            for a in agreger_par_annee([_conso(2024, 1, 1000.0)], date(2024, 12, 31))
            if a.annee == 2024
        ]
        assert annee_2024.quantite_ajustee is None and annee_2024.ajustement is None


class TestAnnualRows:
    def test_an_annual_row_covers_its_whole_year(self):
        """GIVEN an imported annual total stored on January with the annual
        periodicity, and a plain January row the year before
        WHEN the years are aggregated in 2025
        THEN the annual row's year is complete and the other one lacks eleven
        months."""
        rows = [
            _conso(2024, 1, 12000.0, periodicite="annuelle"),
            _conso(2023, 1, 1000.0),
        ]
        by_year = {a.annee: a for a in agreger_par_annee(rows, date(2025, 6, 30))}
        assert by_year[2024].statut == ConsommationAgregationStatutEnum.renseignee
        assert by_year[2024].mois_manquants == []
        assert by_year[2024].quantite == 12000.0
        assert by_year[2023].statut == ConsommationAgregationStatutEnum.donnee_manquante
        assert by_year[2023].mois_manquants == list(range(2, 13))
