"""DB-backed tests for the MCP entry services of PDL consumptions and deliveries.

Covers the correction of a month (creation, update, arbitration) and the bulk
entries (simulation, confirmation, per-item errors, all-or-nothing) against a
real database. Audit helpers are mocked at the service boundary, as they write
through the global session factory.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.enums.consommation_motif import ConsommationMotifEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.saisie_masse import (
    ConsommationCorrectionActionEnum,
    SaisieMasseStatutEnum,
)
from app.exceptions.consommation_pdl import (
    ConsommationPDLMotifRequisError,
    SaisieMasseInvalideError,
)
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.schemas.consommation_pdl import (
    ConsommationPDLCorrectionRequest,
    ConsommationPDLManualInput,
    ConsommationPDLResponse,
    ConsommationsPDLSaisieMasseRequest,
)
from app.schemas.livraison_pdl import (
    LivraisonSaisieMasseItem,
    LivraisonsSaisieMasseRequest,
)
from app.services.consommation_pdl import (
    corriger_consommation_pdl,
    saisir_consommations_pdl,
)
from app.services.livraison_pdl import saisir_livraisons

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLConflitFactory,
    ConsommationPDLFactory,
)
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.user import UserFactory


@pytest.fixture
async def op(integration_db_session):
    """Parent organisme public required by the PDL op_id FK."""
    return await OrganismePublicFactory.create(session=integration_db_session)


@pytest.fixture
async def pdl(integration_db_session, op):
    """A network (electricity) PDL."""
    return await PDLElectriciteFactory.create(session=integration_db_session, op=op)


@pytest.fixture
async def pdl_propane(integration_db_session, op):
    """An off-network propane PDL, bought in m3 (litre is not allowed)."""
    return await PDLOffNetworkFactory.create(
        session=integration_db_session, op=op, type_energie="propane", unit="m3"
    )


@pytest.fixture
async def current_user(integration_db_session):
    """The acting user (saisie_user_id references the users table)."""
    user = await UserFactory.create(session=integration_db_session)
    return SimpleNamespace(id=user.id, prenom="Ada", nom="Lovelace", email=user.email)


@pytest.fixture(autouse=True)
def audit_mocks():
    """Mock the audit helpers imported by the consommation_pdl service."""
    with (
        patch(
            "app.services.consommation_pdl.log_create_audit", new_callable=AsyncMock
        ) as create_mock,
        patch(
            "app.services.consommation_pdl.log_update_audit", new_callable=AsyncMock
        ) as update_mock,
    ):
        yield create_mock, update_mock


async def _rows(session, pdl_id) -> list[ConsommationPDL]:
    stmt = select(ConsommationPDL).where(ConsommationPDL.pdl_id == pdl_id)
    return list((await session.execute(stmt)).scalars())


async def _livraisons(session, pdl_id) -> list[LivraisonPDL]:
    stmt = select(LivraisonPDL).where(LivraisonPDL.pdl_id == pdl_id)
    return list((await session.execute(stmt)).scalars())


def _correction(pdl_id, **overrides) -> ConsommationPDLCorrectionRequest:
    values = {"pdl_id": pdl_id, "annee": 2025, "mois": 3, "consommation": 1520.0}
    return ConsommationPDLCorrectionRequest(**(values | overrides))


def _statut(row: ConsommationPDL) -> ConsommationStatutEnum:
    return ConsommationPDLResponse.model_validate(row).statut


class TestCorrigerConsommationPdl:
    @pytest.mark.asyncio
    async def test_empty_month_is_created(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN a PDL without consumption in March 2025
        # WHEN correcting March 2025 to 1 520 kWh
        row, action = await corriger_consommation_pdl(
            integration_db_session, _correction(pdl.id), current_user
        )

        # THEN a manual row is created
        assert action == ConsommationCorrectionActionEnum.creee
        assert row.consommation == 1520.0
        assert _statut(row) == ConsommationStatutEnum.manuelle

    @pytest.mark.asyncio
    async def test_manual_month_is_updated(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN a manual entry in March 2025
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=3
        )

        # WHEN correcting it to 1 520 kWh
        row, action = await corriger_consommation_pdl(
            integration_db_session, _correction(pdl.id), current_user
        )

        # THEN the same row carries the new value, still a manual one
        assert action == ConsommationCorrectionActionEnum.corrigee
        assert row.consommation == 1520.0
        assert len(await _rows(integration_db_session, pdl.id)) == 1

    @pytest.mark.asyncio
    async def test_telemetered_month_is_arbitrated_with_the_motif(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN a telemetered March 2025 with no retained source
        await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=3
        )

        # WHEN correcting it to 1 520 kWh with a motif
        row, action = await corriger_consommation_pdl(
            integration_db_session,
            _correction(pdl.id, motif=ConsommationMotifEnum.erreur_compteur),
            current_user,
        )

        # THEN the manual value is retained over the telemetered one, no conflict
        assert action == ConsommationCorrectionActionEnum.arbitree
        assert row.consommation == 1520.0
        assert row.consommation_api == 1300.0
        assert _statut(row) == ConsommationStatutEnum.correction_manuelle

    @pytest.mark.asyncio
    async def test_conflict_without_motif_is_refused(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN a March 2025 in conflict (manual and telemetered values differ)
        await ConsommationPDLConflitFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=3
        )

        # WHEN correcting it without a motif
        # THEN the motif is required and the row is left untouched
        with pytest.raises(ConsommationPDLMotifRequisError):
            await corriger_consommation_pdl(
                integration_db_session, _correction(pdl.id), current_user
            )
        (row,) = await _rows(integration_db_session, pdl.id)
        assert row.consommation == 1234.56


class TestSaisirConsommationsPdl:
    @staticmethod
    def _request(pdl_id, mois, confirmer=False, annee=2025):
        return ConsommationsPDLSaisieMasseRequest(
            pdl_id=pdl_id,
            items=[
                ConsommationPDLManualInput(annee=annee, mois=m, consommation=100.0)
                for m in mois
            ],
            confirmer=confirmer,
        )

    @pytest.mark.asyncio
    async def test_twelve_months_with_two_present(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN January and February 2025 already entered
        for mois in (1, 2):
            await ConsommationPDLFactory.create(
                session=integration_db_session, pdl=pdl, annee=2025, mois=mois
            )

        # WHEN simulating the entry of the twelve months of 2025
        simulation = await saisir_consommations_pdl(
            integration_db_session, self._request(pdl.id, range(1, 13)), current_user
        )

        # THEN 10 months are to create, 2 already present, nothing is written
        assert simulation.ecrit is False
        assert simulation.nombre_par_statut == {
            SaisieMasseStatutEnum.deja_presente: 2,
            SaisieMasseStatutEnum.a_creer: 10,
        }
        assert simulation.quantite_totale == 1000.0
        assert len(await _rows(integration_db_session, pdl.id)) == 2

        # WHEN confirming the same entry
        recap = await saisir_consommations_pdl(
            integration_db_session,
            self._request(pdl.id, range(1, 13), confirmer=True),
            current_user,
        )

        # THEN exactly 10 rows are created and the 2 present ones are ignored
        assert recap.ecrit is True
        assert recap.nombre_par_statut == {
            SaisieMasseStatutEnum.ignoree: 2,
            SaisieMasseStatutEnum.creee: 10,
        }
        assert len(await _rows(integration_db_session, pdl.id)) == 12

    @pytest.mark.asyncio
    async def test_telemetered_month_is_reported(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN a telemetered March 2025
        await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=3
        )

        # WHEN simulating an entry of March 2025
        recap = await saisir_consommations_pdl(
            integration_db_session, self._request(pdl.id, [3]), current_user
        )

        # THEN the month is reported as covered by a telemetered value
        assert recap.items[0].statut == SaisieMasseStatutEnum.telereleve_en_conflit

    @pytest.mark.asyncio
    async def test_invalid_months_are_reported_then_block_the_confirmation(
        self, integration_db_session, pdl, current_user
    ):
        # GIVEN an entry with a valid month, a duplicated month and a future month
        request = ConsommationsPDLSaisieMasseRequest(
            pdl_id=pdl.id,
            items=[
                ConsommationPDLManualInput(annee=2025, mois=1, consommation=100.0),
                ConsommationPDLManualInput(annee=2025, mois=1, consommation=120.0),
                ConsommationPDLManualInput(annee=2099, mois=1, consommation=100.0),
            ],
        )

        # WHEN simulating it
        recap = await saisir_consommations_pdl(
            integration_db_session, request, current_user
        )

        # THEN each invalid item is reported without blocking the others
        assert [item.statut for item in recap.items] == [
            SaisieMasseStatutEnum.a_creer,
            SaisieMasseStatutEnum.invalide,
            SaisieMasseStatutEnum.invalide,
        ]
        assert all(item.message for item in recap.items[1:])

        # WHEN confirming it
        # THEN the whole entry is refused and nothing is written
        with pytest.raises(SaisieMasseInvalideError):
            await saisir_consommations_pdl(
                integration_db_session,
                request.model_copy(update={"confirmer": True}),
                current_user,
            )
        assert await _rows(integration_db_session, pdl.id) == []


class TestSaisirLivraisons:
    @staticmethod
    def _item(jour, quantite=500.0, unit=None) -> LivraisonSaisieMasseItem:
        return LivraisonSaisieMasseItem(
            date_livraison=date(2025, 1, jour), quantite_livree=quantite, unit=unit
        )

    @pytest.mark.asyncio
    async def test_incompatible_unit_is_invalid(
        self, integration_db_session, pdl_propane, current_user
    ):
        # GIVEN a delivery in litres on a propane PDL
        request = LivraisonsSaisieMasseRequest(
            pdl_id=pdl_propane.id,
            items=[self._item(10), self._item(20, unit=EnergyStorageUnitEnum.litre)],
        )

        # WHEN simulating the entry
        recap = await saisir_livraisons(integration_db_session, request, current_user)

        # THEN the litre delivery is invalid, the other one is to create
        assert [item.statut for item in recap.items] == [
            SaisieMasseStatutEnum.a_creer,
            SaisieMasseStatutEnum.invalide,
        ]

    @pytest.mark.asyncio
    async def test_possible_duplicates_are_ignored_unless_forced(
        self, integration_db_session, pdl_propane, current_user
    ):
        # GIVEN an existing delivery of 500 on 2025-01-10
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl_propane,
            date_livraison=date(2025, 1, 10),
            quantite_livree=500.0,
            unit="m3",
        )
        # AND an entry repeating it, plus a delivery given twice in the call
        items = [self._item(10), self._item(20), self._item(20), self._item(25)]

        # WHEN confirming without forcing the duplicates
        recap = await saisir_livraisons(
            integration_db_session,
            LivraisonsSaisieMasseRequest(
                pdl_id=pdl_propane.id, items=items, confirmer=True
            ),
            current_user,
        )

        # THEN only the first of each distinct delivery is created
        assert recap.nombre_par_statut == {
            SaisieMasseStatutEnum.ignoree: 2,
            SaisieMasseStatutEnum.creee: 2,
        }
        assert len(await _livraisons(integration_db_session, pdl_propane.id)) == 3

        # WHEN confirming the repeated delivery again with creerDoublons
        recap = await saisir_livraisons(
            integration_db_session,
            LivraisonsSaisieMasseRequest(
                pdl_id=pdl_propane.id,
                items=[self._item(25)],
                confirmer=True,
                creer_doublons=True,
            ),
            current_user,
        )

        # THEN it is created as a distinct delivery
        assert recap.items[0].statut == SaisieMasseStatutEnum.creee
        assert len(await _livraisons(integration_db_session, pdl_propane.id)) == 4
