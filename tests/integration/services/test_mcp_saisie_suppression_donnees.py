"""Services behind the dedicated MCP tools on vehicle entries and PDL data deletion.

Run against the real database: the vehicle entry must leave the energies it is
not given untouched, the recap must match what the bulk deletion removes
(telemetered months kept), and every deleted delivery is audited.
"""

from datetime import date
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_LIVRAISON_PDL
from app.enums.pdl_class import PDLClassEnum
from app.enums.saisie_vehicule_action import SaisieVehiculeActionEnum
from app.models.consommation_eau import ConsommationEau
from app.models.consommation_pdl import ConsommationPDL
from app.models.consommation_vehicule import ConsommationVehicule
from app.models.livraison_pdl import LivraisonPDL
from app.schemas.consommation_vehicule import ConsommationVehiculeSaisie
from app.services import (
    consommation_vehicule as consommation_vehicule_service,
    livraison_pdl as livraison_pdl_service,
    pdl as pdl_service,
)
from app.services.consommation_vehicule import create_or_merge

from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLFactory,
)
from tests.factory.consommation_vehicule import ConsommationVehiculeFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import (
    PDLEauFactory,
    PDLElectriciteFactory,
    PDLOffNetworkFactory,
)


class TestCreateOrMerge:
    async def test_existing_year_only_given_energy_changes(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a year already entered for the four energies
        op = await OrganismePublicFactory.create(session=integration_db_session)
        row = await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2024
        )

        # WHEN 500 L of essence are entered for that year
        stored, action = await create_or_merge(
            integration_db_session,
            ConsommationVehiculeSaisie(
                op_id=op.id,
                annee=2024,
                essence={"valeur": 500, "unit": "litre", "nombre_vehicules": 10},
            ),
        )

        # THEN only essence changed, on the same row
        assert action is SaisieVehiculeActionEnum.completee
        assert stored.id == row.id
        assert stored.essence_valeur == 500
        assert (stored.diesel_valeur, stored.gaz_valeur, stored.electrique_valeur) == (
            1500.0,
            300.0,
            5000.0,
        )
        assert stored.consommation_kwh_totale == round(
            stored.essence_kwh + 14550.0 + 2790.0 + 5000.0, 2
        )

    async def test_empty_year_is_created_with_other_energies_at_zero(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN an organisme without any vehicle row for 2024
        op = await OrganismePublicFactory.create(session=integration_db_session)

        # WHEN 500 L of essence are entered for 2024
        stored, action = await create_or_merge(
            integration_db_session,
            ConsommationVehiculeSaisie(
                op_id=op.id, annee=2024, essence={"valeur": 500, "unit": "litre"}
            ),
        )

        # THEN the year is created, the three other energies at zero
        assert action is SaisieVehiculeActionEnum.creee
        assert stored.essence_valeur == 500
        assert (stored.diesel_valeur, stored.gaz_valeur, stored.electrique_valeur) == (
            0,
            0,
            0,
        )
        rows = (
            await integration_db_session.execute(
                select(ConsommationVehicule).where(ConsommationVehicule.op_id == op.id)
            )
        ).scalars()
        assert len(list(rows)) == 1

    async def test_energies_sent_as_null_are_ignored_on_an_empty_year(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN an organisme without any vehicle row for 2024
        op = await OrganismePublicFactory.create(session=integration_db_session)

        # WHEN essence is entered and the other energies are sent as null,
        # as a model filling every optional field does
        stored, action = await create_or_merge(
            integration_db_session,
            ConsommationVehiculeSaisie.model_validate(
                {
                    "opId": op.id,
                    "annee": 2024,
                    "essence": {"valeur": 500, "unit": "litre"},
                    "diesel": None,
                    "gaz": None,
                    "electrique": None,
                }
            ),
        )

        # THEN the year is created as if the null energies were left out
        assert action is SaisieVehiculeActionEnum.creee
        assert stored.essence_valeur == 500
        assert (stored.diesel_valeur, stored.gaz_valeur, stored.electrique_valeur) == (
            0,
            0,
            0,
        )

    async def test_existing_year_update_is_audited_with_new_values(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a year already entered for the four energies
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2024
        )

        # WHEN 500 L of essence are entered for that year
        with patch.object(
            consommation_vehicule_service, "log_update_audit", new_callable=AsyncMock
        ) as mock_log_update:
            await create_or_merge(
                integration_db_session,
                ConsommationVehiculeSaisie(
                    op_id=op.id,
                    annee=2024,
                    essence={"valeur": 500, "unit": "litre", "nombre_vehicules": 10},
                ),
            )

        # THEN the audit row carries the real new essence value
        kwargs = mock_log_update.await_args.kwargs
        assert kwargs["new_values"]["essence_valeur"] == 500
        assert None not in kwargs["new_values"].values()


async def _pdl(session: AsyncSession, factory):
    """A PDL of the given factory, owned by a fresh organisme."""
    op = await OrganismePublicFactory.create(session=session)
    return await factory.create(session=session, op_id=op.id)


async def _network_pdl_with_mixed_rows(session: AsyncSession):
    """Network PDL with two manual months, one corrected and one API-only month."""
    pdl = await _pdl(session, PDLElectriciteFactory)
    for mois, valeur in ((3, 100.0), (5, 250.5)):
        await ConsommationPDLFactory.create(
            session=session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=mois,
            consommation=valeur,
        )
    await ConsommationPDLAvecAPIFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=2025, mois=1
    )
    await ConsommationPDLAPISeuleFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=2025, mois=8
    )
    return await pdl_service.get_pdl(session, pdl.id)


class TestPdlDonneesDeletionSummary:
    async def test_network_pdl_counts_manual_rows_and_keeps_telemetered_ones(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a network PDL with two manual months and two telemetered months
        pdl = await _network_pdl_with_mixed_rows(integration_db_session)

        # WHEN building the recap
        summary = await pdl_service.get_pdl_donnees_deletion_summary(
            integration_db_session, pdl
        )

        # THEN only the manual months are deletable, the telemetered ones kept
        assert summary.classe == PDLClassEnum.electricite
        assert summary.nombre_lignes_supprimables == 2
        assert summary.nombre_lignes_telerelevees_conservees == 2
        assert summary.premier_mois == date(2025, 3, 1)
        assert summary.dernier_mois == date(2025, 5, 1)
        assert [(t.unite, t.quantite) for t in summary.totaux] == [("kwh", 350.5)]

    async def test_off_network_pdl_sums_deliveries_per_unit(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN an off-network PDL (m3) with deliveries in m3 and in litres
        pdl = await _pdl(integration_db_session, PDLOffNetworkFactory)
        for day, quantite, unit in (
            (date(2024, 11, 20), 300.0, "m3"),
            (date(2025, 1, 10), 100.0, "m3"),
            (date(2025, 2, 3), 150.0, "litre"),
        ):
            await LivraisonFactory.create(
                session=integration_db_session,
                pdl=pdl,
                pdl_id=pdl.id,
                date_livraison=day,
                quantite_livree=quantite,
                unit=unit,
            )
        pdl = await pdl_service.get_pdl(integration_db_session, pdl.id)

        # WHEN building the recap
        summary = await pdl_service.get_pdl_donnees_deletion_summary(
            integration_db_session, pdl
        )

        # THEN it covers every delivery, months truncated, one total per unit
        assert summary.nombre_lignes_supprimables == 3
        assert summary.nombre_lignes_telerelevees_conservees == 0
        assert summary.premier_mois == date(2024, 11, 1)
        assert summary.dernier_mois == date(2025, 2, 1)
        assert [(t.unite, t.quantite) for t in summary.totaux] == [
            ("litre", 150.0),
            ("m3", 400.0),
        ]

    async def test_pdl_without_data_gives_an_empty_recap(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a network PDL without any consumption
        pdl = await _pdl(integration_db_session, PDLElectriciteFactory)
        pdl = await pdl_service.get_pdl(integration_db_session, pdl.id)

        # WHEN building the recap
        summary = await pdl_service.get_pdl_donnees_deletion_summary(
            integration_db_session, pdl
        )

        # THEN everything is at zero, without any period
        assert summary.nombre_lignes_supprimables == 0
        assert summary.premier_mois is None
        assert summary.dernier_mois is None
        assert summary.totaux == []


class TestWaterPdlDonneesDeletion:
    async def test_the_recap_covers_every_entered_year(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a water meter with two entered years
        pdl = await _pdl(integration_db_session, PDLEauFactory)
        for annee, volume in ((2023, 1250.0), (2024, 1310.5)):
            await ConsommationEauFactory.create(
                session=integration_db_session,
                pdl=pdl,
                pdl_id=pdl.id,
                annee=annee,
                volume=volume,
            )
        pdl = await pdl_service.get_pdl(integration_db_session, pdl.id)

        # WHEN building the recap
        summary = await pdl_service.get_pdl_donnees_deletion_summary(
            integration_db_session, pdl
        )

        # THEN it covers both years, in m³, dated at the first day of the year
        assert summary.classe == PDLClassEnum.eau
        assert summary.nombre_lignes_supprimables == 2
        assert summary.nombre_lignes_telerelevees_conservees == 0
        assert summary.premier_mois == date(2023, 1, 1)
        assert summary.dernier_mois == date(2024, 1, 1)
        assert [(t.unite, t.quantite) for t in summary.totaux] == [("m3", 2560.5)]

    async def test_deleting_the_data_removes_every_year(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a water meter with two entered years
        pdl = await _pdl(integration_db_session, PDLEauFactory)
        for annee in (2023, 2024):
            await ConsommationEauFactory.create(
                session=integration_db_session,
                pdl=pdl,
                pdl_id=pdl.id,
                annee=annee,
            )
        pdl = await pdl_service.get_pdl(integration_db_session, pdl.id)

        # WHEN deleting its data
        deleted = await pdl_service.delete_pdl_donnees(integration_db_session, pdl)

        # THEN both years are gone and the meter is kept
        assert deleted == 2
        remaining = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationEau)
            .where(ConsommationEau.pdl_id == pdl.id)
        )
        assert remaining == 0
        assert await pdl_service.get_pdl(integration_db_session, pdl.id) is not None


class TestDeletePdlDonnees:
    async def test_network_pdl_keeps_telemetered_months(
        self, integration_db_session: AsyncSession
    ):
        # GIVEN a network PDL with two manual months and two telemetered months
        pdl = await _network_pdl_with_mixed_rows(integration_db_session)
        summary = await pdl_service.get_pdl_donnees_deletion_summary(
            integration_db_session, pdl
        )

        # WHEN deleting its data
        deleted = await pdl_service.delete_pdl_donnees(integration_db_session, pdl)

        # THEN the recap matches what was deleted, telemetered months remain
        assert deleted == summary.nombre_lignes_supprimables == 2
        remaining = (
            await integration_db_session.execute(
                select(ConsommationPDL.mois).where(ConsommationPDL.pdl_id == pdl.id)
            )
        ).scalars()
        assert sorted(remaining) == [1, 8]


class TestLivraisonDeletionAudit:
    @patch.object(livraison_pdl_service, "log_delete_audit", new_callable=AsyncMock)
    async def test_bulk_deletion_audits_each_delivery(
        self, mock_log_delete, integration_db_session: AsyncSession
    ):
        # GIVEN an off-network PDL with two deliveries
        pdl = await _pdl(integration_db_session, PDLOffNetworkFactory)
        livraisons = [
            await LivraisonFactory.create(
                session=integration_db_session,
                pdl=pdl,
                pdl_id=pdl.id,
                date_livraison=day,
            )
            for day in (date(2025, 1, 15), date(2025, 3, 2))
        ]

        # WHEN deleting the data of the PDL
        deleted = await pdl_service.delete_pdl_donnees(
            integration_db_session,
            await pdl_service.get_pdl(integration_db_session, pdl.id),
        )

        # THEN both deliveries are gone and each one has its DELETE audit row
        assert deleted == 2
        assert mock_log_delete.await_count == 2
        calls = {
            call.kwargs["entity_id"]: call.kwargs
            for call in mock_log_delete.await_args_list
        }
        assert set(calls) == {livraison.id for livraison in livraisons}
        first = calls[livraisons[0].id]
        assert first["entity_type"] == ENTITY_LIVRAISON_PDL
        assert first["entity_name"] == "15/01/2025"
        assert first["parent_entity_id"] == pdl.id

    @patch.object(livraison_pdl_service, "log_delete_audit", new_callable=AsyncMock)
    async def test_single_deletion_is_audited(
        self, mock_log_delete, integration_db_session: AsyncSession
    ):
        # GIVEN one delivery
        pdl = await _pdl(integration_db_session, PDLOffNetworkFactory)
        livraison = await LivraisonFactory.create(
            session=integration_db_session, pdl=pdl, pdl_id=pdl.id
        )

        # WHEN deleting it
        deleted = await livraison_pdl_service.delete_livraison(
            integration_db_session, livraison.id
        )

        # THEN it is gone and audited once
        assert deleted is True
        remaining = await integration_db_session.scalar(
            select(LivraisonPDL.id).where(LivraisonPDL.id == livraison.id)
        )
        assert remaining is None
        mock_log_delete.assert_awaited_once()
        assert mock_log_delete.await_args.kwargs["entity_id"] == livraison.id

    @patch.object(livraison_pdl_service, "log_delete_audit", new_callable=AsyncMock)
    async def test_unknown_delivery_is_not_audited(
        self, mock_log_delete, integration_db_session: AsyncSession
    ):
        # GIVEN no delivery with that id
        # WHEN deleting it
        deleted = await livraison_pdl_service.delete_livraison(
            integration_db_session, uuid4()
        )

        # THEN nothing is deleted nor audited
        assert deleted is False
        mock_log_delete.assert_not_awaited()
