"""Integration tests for GET /kpis/consommations-pdl (consumption KPIs)."""

from datetime import date, timedelta
from uuid import uuid4

from app.constants.date import FRENCH_MONTHS
from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLFactory,
)
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestGetConsommationPDLKPI:
    """Tests for GET /kpis/consommations-pdl."""

    async def test_kpi_nominal(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Reference-period sums exclude other years; latest entry is returned."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        # Reference period spans Jan 1st → end of the previous month, so its
        # year is the year of the previous month (rolls back in January).
        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        # Two entries on the reference year, one on the year before
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            consommation=1000.0,
            cout=150.0,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=2,
            consommation=500.0,
            cout=75.0,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref - 1,
            mois=12,
            consommation=900.0,
            cout=135.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"] == {
            "quantite": 1500.0,
            "quantiteAjustee": None,
            "cout": 225.0,
            "unite": pdl.unit,
            "couverture": {
                "du": date(annee_ref, 1, 1).isoformat(),
                "au": previous_month_last_day.isoformat(),
            },
        }
        assert data["dernierReleve"] == {
            "annee": annee_ref,
            "mois": 2,
            "quantite": 500.0,
            "cout": 75.0,
            "libelle": f"{FRENCH_MONTHS[2]} {annee_ref}",
            "unite": pdl.unit,
        }
        assert data["conflits"] == {"nombre": 0, "mois": []}
        assert data["couvertureMois"] == {
            "moisCouverts": 2,
            "moisTotal": 12,
            "saisiesManuelles": 2,
        }

    async def test_kpi_annual_total_counts_its_months(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN an imported yearly total as the only row of the reference year
        WHEN the KPIs are read
        THEN every month that could have been entered counts as covered and the
        latest entry is labelled as the year."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year
        mois_attendus = today.month - 1 if annee_ref == today.year else 12
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            periodicite="annuelle",
            consommation=12000.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 12000.0
        assert data["couvertureMois"]["moisCouverts"] == mois_attendus
        assert data["dernierReleve"]["libelle"] == f"Année {annee_ref}"
        assert data["dernierReleve"]["mois"] == 1

    async def test_kpi_with_missing_cost(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Totals only sum provided costs; latest entry can have a null cost."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            consommation=1000.0,
            cout=150.0,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=2,
            consommation=500.0,
            cout=None,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 1500.0
        assert data["anneeCourante"]["cout"] == 150.0
        assert data["dernierReleve"]["quantite"] == 500.0
        assert data["dernierReleve"]["cout"] is None

    async def test_kpi_no_consumption_returns_null_values(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL without any entry returns null values without a 500 error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        assert response.json() == {
            "anneeCourante": None,
            "dernierReleve": None,
            "conflits": {"nombre": 0, "mois": []},
            "couvertureMois": {
                "moisCouverts": 0,
                "moisTotal": 12,
                "saisiesManuelles": 0,
            },
        }

    async def test_kpi_only_previous_year_entries(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Without reference-year entries, sums are 0 but the latest entry is kept."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref - 1,
            mois=12,
            consommation=900.0,
            cout=135.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 0.0
        assert data["anneeCourante"]["cout"] == 0.0
        assert data["anneeCourante"]["unite"] == pdl.unit
        assert data["anneeCourante"]["couverture"] == {
            "du": date(annee_ref, 1, 1).isoformat(),
            "au": previous_month_last_day.isoformat(),
        }
        assert data["dernierReleve"] == {
            "annee": annee_ref - 1,
            "mois": 12,
            "quantite": 900.0,
            "cout": 135.0,
            "libelle": f"décembre {annee_ref - 1}",
            "unite": pdl.unit,
        }

    async def test_kpi_applies_source_priority_rule(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Each row contributes its effective value to the sums.

        - manual-only row: manual value
        - unresolved conflict: manual value wins by default
        - conflict arbitrated to 'api': API value
        - API-only row: API value, no cost contribution
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        # Manual-only row → contributes 1000.0 / 150.0
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            consommation=1000.0,
            cout=150.0,
        )
        # Unresolved conflict → the manual value wins → 200.0 / 30.0
        await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=2,
            consommation=200.0,
            cout=30.0,
            consommation_api=999.0,
        )
        # Conflict arbitrated to 'api' → the API value wins → 400.0 / 45.0
        await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=3,
            consommation=300.0,
            cout=45.0,
            consommation_api=400.0,
            source_retenue="api",
        )
        # API-only row (latest) → 500.0, no cost
        await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=4,
            consommation_api=500.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        # 1000 (manual) + 200 (manual wins) + 400 (api selected) + 500 (api only)
        assert data["anneeCourante"]["quantite"] == 2100.0
        # 150 + 30 + 45; the API-only row contributes no cost
        assert data["anneeCourante"]["cout"] == 225.0
        # Latest entry is the API-only row: API quantity, null cost
        assert data["dernierReleve"] == {
            "annee": annee_ref,
            "mois": 4,
            "quantite": 500.0,
            "cout": None,
            "libelle": f"{FRENCH_MONTHS[4]} {annee_ref}",
            "unite": pdl.unit,
        }

    async def test_kpi_conflicts_and_coverage(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Conflicts span all years; coverage counts the reference year only."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        # Reference year: one manual row, one unresolved conflict
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            consommation=1000.0,
            cout=150.0,
        )
        await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=2,
            consommation=200.0,
            cout=30.0,
            consommation_api=999.0,
        )
        # Previous year: another unresolved conflict (still surfaced)
        await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref - 1,
            mois=5,
            consommation=300.0,
            cout=45.0,
            consommation_api=350.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["conflits"] == {
            "nombre": 2,
            "mois": [
                {
                    "annee": annee_ref - 1,
                    "mois": 5,
                    "libelle": f"{FRENCH_MONTHS[5]} {annee_ref - 1}",
                },
                {
                    "annee": annee_ref,
                    "mois": 2,
                    "libelle": f"{FRENCH_MONTHS[2]} {annee_ref}",
                },
            ],
        }
        # Coverage is reference-year only: 2 months with a value
        assert data["couvertureMois"] == {
            "moisCouverts": 2,
            "moisTotal": 12,
            "saisiesManuelles": 2,
        }

    async def test_kpi_zero_values_count_as_readings(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A month at 0 is covered and can be the latest reading."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        today = date.today()
        previous_month_last_day = today.replace(day=1) - timedelta(days=1)
        annee_ref = previous_month_last_day.year

        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=1,
            consommation=1000.0,
            cout=150.0,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee_ref,
            mois=2,
            consommation=0.0,
            cout=0.0,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 1000.0
        assert data["anneeCourante"]["cout"] == 150.0
        assert data["dernierReleve"]["mois"] == 2
        assert data["dernierReleve"]["quantite"] == 0.0
        assert data["couvertureMois"]["moisCouverts"] == 2
        assert "enAttente" not in data["couvertureMois"]

    async def test_kpi_access_denied(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
    ):
        """A user without permission on the PDL's OP gets a 422 (existence hidden)."""
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 422

    async def test_kpi_pdl_not_found(self, authenticated_async_client):
        """A non-existent PDL returns a 422 (query validation error)."""
        fake_id = uuid4()

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-pdl"),
            params={"pdlId": str(fake_id)},
        )

        assert response.status_code == 422
