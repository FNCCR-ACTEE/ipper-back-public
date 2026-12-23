"""Integration tests for GET /kpis/livraisons-pdl (delivery KPIs)."""

from datetime import date
from uuid import uuid4

import pytest

from app.constants.date import FRENCH_MONTHS
from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum

from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


@pytest.fixture
async def livraison_kpi_hierarchy(integration_db_session):
    """Create the hierarchy for delivery KPI tests: OP -> Site -> PDL (off-network)."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Livraison KPI"
    )
    pdl = await PDLOffNetworkFactory.create(
        session=integration_db_session,
        op=op,
        type_energie=EnergyTypeEnum.fioul_domestique.value,
        unit="litre",
        custom_identifier="PDL_OFF_KPI_001",
    )

    return {"op": op, "site": site, "pdl": pdl}


class TestGetLivraisonPDLKPI:
    """Tests for GET /kpis/livraisons-pdl."""

    async def test_kpi_nominal(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Current-year totals exclude previous years; latest delivery is returned."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_kpi_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_kpi_hierarchy["pdl"]
        today = date.today()

        # One delivery in the current year (dated today, always <= today and
        # >= Jan 1st), one in the previous year (excluded from the totals).
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=today,
            quantite_livree=1000.0,
            unit="litre",
            cout=1250.50,
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=date(today.year - 1, 6, 15),
            quantite_livree=800.0,
            unit="litre",
            cout=1000.00,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"] == {
            "quantite": 1000.0,
            "quantiteAjustee": None,
            "cout": 1250.50,
            "unite": pdl.unit,
            "couverture": {
                "du": date(today.year, 1, 1).isoformat(),
                "au": today.isoformat(),
            },
        }
        assert data["dernierReleve"] == {
            "annee": today.year,
            "mois": today.month,
            "quantite": 1000.0,
            "cout": 1250.50,
            "libelle": f"{FRENCH_MONTHS[today.month]} {today.year}",
            "unite": pdl.unit,
            "dateLivraison": today.isoformat(),
        }

    async def test_kpi_sums_multiple_current_year_deliveries(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Several current-year deliveries are summed into anneeCourante."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_kpi_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_kpi_hierarchy["pdl"]
        today = date.today()

        # Two deliveries dated today so the scenario is valid on any run date
        # (including January 1st, where no earlier current-year date exists).
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=today,
            quantite_livree=1000.0,
            unit="litre",
            cout=1250.50,
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=today,
            quantite_livree=800.0,
            unit="litre",
            cout=1000.00,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 1800.0
        assert data["anneeCourante"]["cout"] == 2250.50
        assert data["anneeCourante"]["unite"] == pdl.unit
        assert data["dernierReleve"]["dateLivraison"] == today.isoformat()
        assert data["dernierReleve"]["annee"] == today.year
        assert data["dernierReleve"]["mois"] == today.month
        assert data["dernierReleve"]["unite"] == pdl.unit

    async def test_kpi_with_missing_cost(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Totals only sum provided costs; latest delivery can have a null cost."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_kpi_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_kpi_hierarchy["pdl"]
        today = date.today()

        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=today,
            quantite_livree=1000.0,
            unit="litre",
            cout=1250.50,
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=today,
            quantite_livree=800.0,
            unit="litre",
            cout=None,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 1800.0
        assert data["anneeCourante"]["cout"] == 1250.50
        assert data["dernierReleve"]["dateLivraison"] == today.isoformat()

    async def test_kpi_no_delivery_returns_null_values(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL without any delivery returns null values without a 500 error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_kpi_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_kpi_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        assert response.json() == {
            "anneeCourante": None,
            "dernierReleve": None,
        }

    async def test_kpi_only_previous_year_deliveries(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Without current-year deliveries, totals are 0 but the latest is kept."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_kpi_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_kpi_hierarchy["pdl"]
        today = date.today()
        delivery_date = date(today.year - 1, 6, 15)

        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=delivery_date,
            quantite_livree=800.0,
            unit="litre",
            cout=1000.00,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["anneeCourante"]["quantite"] == 0.0
        assert data["anneeCourante"]["cout"] == 0.0
        assert data["anneeCourante"]["unite"] == pdl.unit
        assert data["anneeCourante"]["couverture"] == {
            "du": date(today.year, 1, 1).isoformat(),
            "au": today.isoformat(),
        }
        assert data["dernierReleve"] == {
            "annee": delivery_date.year,
            "mois": delivery_date.month,
            "quantite": 800.0,
            "cout": 1000.00,
            "libelle": f"{FRENCH_MONTHS[delivery_date.month]} {delivery_date.year}",
            "unite": pdl.unit,
            "dateLivraison": delivery_date.isoformat(),
        }

    async def test_kpi_access_denied(
        self,
        livraison_kpi_hierarchy,
        authenticated_async_client,
    ):
        """A user without permission on the PDL's OP gets a 422 (existence hidden)."""
        pdl = livraison_kpi_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 422

    async def test_kpi_pdl_not_found(self, authenticated_async_client):
        """A non-existent PDL returns a 422 (query validation error)."""
        fake_id = uuid4()

        response = await authenticated_async_client.get(
            build_api_url("kpis/livraisons-pdl"),
            params={"pdlId": str(fake_id)},
        )

        assert response.status_code == 422
