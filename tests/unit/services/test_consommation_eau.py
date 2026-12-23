"""Unit tests for the annual water consumption service.

Only the pure helpers are covered here: the yearly window of the history, the
classification of a bulk entry and the proration of a share. The queries and
the writes are exercised by the integration tests.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from sqlalchemy.exc import IntegrityError

from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.consommation_eau import ConsommationEauYearsConflictError
from app.schemas.consommation_eau import ConsommationEauItemSchema
from app.services.consommation_eau import (
    _add_all_or_conflict,
    build_errors,
    build_historique,
    classer_annees,
    proratiser_annees,
)


def _row(annee: int, volume: float = 1000.0):
    """A stored row, only carrying what the helpers read."""
    return SimpleNamespace(
        id=UUID(int=annee),
        annee=annee,
        volume=volume,
        saisie_user_name="Test User",
        saisie_at=datetime(2026, 1, 15, tzinfo=UTC),
    )


class TestBuildHistorique:
    def test_is_empty_without_any_row(self):
        assert build_historique([], date(2026, 6, 1)) == []

    def test_spans_from_the_first_year_to_the_current_one(self):
        historique = build_historique([_row(2023), _row(2025)], date(2026, 6, 1))

        assert [annee.annee for annee in historique] == [2023, 2024, 2025, 2026]
        assert [annee.volume for annee in historique] == [1000.0, None, 1000.0, None]

    def test_a_year_without_value_has_no_identifier_nor_author(self):
        historique = build_historique([_row(2025)], date(2026, 6, 1))
        vide = next(annee for annee in historique if annee.annee == 2026)

        assert vide.id is None
        assert vide.volume is None
        assert vide.saisie_user_name is None
        assert vide.saisie_at is None

    def test_a_year_beyond_the_current_one_extends_the_window(self):
        historique = build_historique([_row(2027)], date(2026, 6, 1))

        assert [annee.annee for annee in historique] == [2027]


class TestClasserAnnees:
    def _item(
        self, annee: int, volume: float | None = 1000.0
    ) -> ConsommationEauItemSchema:
        return ConsommationEauItemSchema(annee=annee, volume=volume)

    def test_classifies_a_new_year(self):
        entrees = classer_annees([self._item(2025)], {}, date(2026, 6, 1))

        assert [entree.statut for entree in entrees] == [SaisieMasseStatutEnum.a_creer]

    def test_ignores_a_year_left_empty(self):
        entrees = classer_annees([self._item(2025, None)], {}, date(2026, 6, 1))

        assert entrees == []

    def test_keeps_the_position_of_every_line(self):
        entrees = classer_annees(
            [self._item(2024, None), self._item(2025)],
            {},
            date(2026, 6, 1),
        )

        assert [entree.index for entree in entrees] == [1]

    def test_refuses_an_already_entered_year(self):
        existing = {2025: _row(2025)}

        entrees = classer_annees([self._item(2025)], existing, date(2026, 6, 1))

        assert entrees[0].statut == SaisieMasseStatutEnum.deja_presente
        assert "déjà saisie" in (entrees[0].message or "")
        assert entrees[0].code == ValidationErrorCodeEnum.annee_deja_saisie

    def test_refuses_the_same_year_twice(self):
        entrees = classer_annees(
            [self._item(2025), self._item(2025)], {}, date(2026, 6, 1)
        )

        assert entrees[0].statut == SaisieMasseStatutEnum.a_creer
        assert entrees[1].statut == SaisieMasseStatutEnum.invalide
        assert entrees[1].code == ValidationErrorCodeEnum.annee_en_double

    def test_refuses_a_year_not_over_yet(self):
        entrees = classer_annees([self._item(2027)], {}, date(2026, 6, 1))

        assert entrees[0].statut == SaisieMasseStatutEnum.invalide
        assert entrees[0].code == ValidationErrorCodeEnum.annee_future

    def test_accepts_the_current_year(self):
        entrees = classer_annees([self._item(2026)], {}, date(2026, 6, 1))

        assert entrees[0].statut == SaisieMasseStatutEnum.a_creer


class TestBuildErrors:
    def _entrees(self):
        return classer_annees(
            [
                ConsommationEauItemSchema(annee=2024, volume=1000.0),
                ConsommationEauItemSchema(annee=2024, volume=1100.0),
            ],
            {2023: _row(2023)},
            date(2026, 6, 1),
        )

    def test_an_entry_that_creates_years_refuses_an_already_entered_year(self):
        entrees = classer_annees(
            [ConsommationEauItemSchema(annee=2023, volume=1000.0)],
            {2023: _row(2023)},
            date(2026, 6, 1),
        )

        errors = build_errors(entrees, refuser_deja_saisie=True)

        assert len(errors) == 1
        assert errors[0]["loc"] == ("body", "annees", 0, "annee")
        assert errors[0]["type"] == "value_error.annee_deja_saisie"

    def test_a_confirmed_bulk_entry_leaves_an_already_entered_year_out(self):
        entrees = classer_annees(
            [ConsommationEauItemSchema(annee=2023, volume=1000.0)],
            {2023: _row(2023)},
            date(2026, 6, 1),
        )

        assert build_errors(entrees, refuser_deja_saisie=False) == []

    def test_an_invalid_line_is_reported_in_both_cases(self):
        errors = build_errors(self._entrees(), refuser_deja_saisie=False)

        assert [error["loc"] for error in errors] == [("body", "annees", 1, "annee")]
        assert errors[0]["type"] == "value_error.annee_en_double"


class TestProratiserAnnees:
    def test_prorates_every_entered_year(self):
        historique = build_historique([_row(2024, 1000.0)], date(2025, 6, 1))

        annees = proratiser_annees(historique, 40.0)

        assert [(annee.annee, annee.volume) for annee in annees] == [
            (2024, 400.0),
            (2025, None),
        ]

    def test_keeps_a_missing_year_without_a_volume(self):
        historique = build_historique([_row(2024, 1000.0)], date(2025, 6, 1))

        assert proratiser_annees(historique, 100.0)[1].volume is None

    def test_prorates_a_zero_rate_to_zero(self):
        historique = build_historique([_row(2024, 1000.0)], date(2024, 6, 1))

        assert proratiser_annees(historique, 0.0)[0].volume == 0.0


def _session() -> AsyncMock:
    """A session whose synchronous ``add`` stays synchronous."""
    session = AsyncMock()
    session.add = MagicMock()
    return session


def _integrity_error(message: str) -> IntegrityError:
    """An IntegrityError shaped like the driver's, with its own constraint."""
    return IntegrityError("INSERT INTO consommation_eau ...", {}, Exception(message))


class TestAddAllOrConflict:
    """The write of a batch, and how a lost race is told apart from a bug."""

    async def test_a_lost_race_becomes_a_conflict_and_rolls_back(self):
        # GIVEN a commit losing the race on the (pdl, year) unique key
        session = _session()
        session.commit.side_effect = _integrity_error(
            "duplicate key value violates unique constraint "
            '"uq_consommation_eau_pdl_id_annee"'
        )

        # WHEN writing the batch
        # THEN it is reported as a conflict and the session is rolled back
        with pytest.raises(ConsommationEauYearsConflictError):
            await _add_all_or_conflict(session, [object()])
        session.rollback.assert_awaited_once()

    async def test_another_integrity_error_keeps_its_own_meaning(self):
        # GIVEN a commit failing on something else (here the meter's foreign key)
        session = _session()
        session.commit.side_effect = _integrity_error(
            'insert or update on table "consommation_eau" violates foreign key '
            'constraint "consommation_eau_pdl_id_fkey"'
        )

        # WHEN writing the batch
        # THEN the original error surfaces instead of a misleading 409
        with pytest.raises(IntegrityError):
            await _add_all_or_conflict(session, [object()])
        session.rollback.assert_awaited_once()

    async def test_a_successful_commit_writes_every_row(self):
        # GIVEN a session accepting the batch
        session = _session()
        rows = [object(), object()]

        # WHEN writing it
        await _add_all_or_conflict(session, rows)

        # THEN every row is added and committed once, without rollback
        assert session.add.call_count == 2
        session.commit.assert_awaited_once()
        session.rollback.assert_not_awaited()
