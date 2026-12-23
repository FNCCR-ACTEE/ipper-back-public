"""Integration tests for LivraisonPDL (Delivery) API endpoints.

Tests the full CRUD lifecycle for deliveries on off-network PDLs.
"""

from datetime import date
from uuid import uuid4

import pytest

from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum

from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


@pytest.fixture
async def livraison_hierarchy(integration_db_session):
    """Create complete hierarchy for livraison tests: OP -> Site -> PDL (off-network)."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Livraison"
    )
    pdl = await PDLOffNetworkFactory.create(
        session=integration_db_session,
        op=op,
        type_energie=EnergyTypeEnum.fioul_domestique.value,
        unit="litre",
        custom_identifier="PDL_OFF_001",
    )

    return {
        "op": op,
        "site": site,
        "pdl": pdl,
    }


@pytest.fixture
async def livraison_with_data(integration_db_session, livraison_hierarchy):
    """Create hierarchy with sample livraison data."""
    pdl = livraison_hierarchy["pdl"]

    livraison1 = await LivraisonFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        date_livraison=date(2025, 1, 15),
        quantite_livree=1000.0,
        unit="litre",
        cout=1250.50,
        stock_avant_livraison=200.0,
    )

    livraison2 = await LivraisonFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        date_livraison=date(2025, 2, 15),
        quantite_livree=800.0,
        unit="litre",
        cout=1000.00,
        stock_avant_livraison=150.0,
    )

    return {
        **livraison_hierarchy,
        "livraison1": livraison1,
        "livraison2": livraison2,
    }


class TestListLivraisons:
    """Tests for GET /livraisons_pdl (list deliveries for a PDL)."""

    async def test_list_livraisons_empty(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test listing returns empty list for PDL with no deliveries."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["total"] == 0

    async def test_list_livraisons_success(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test listing returns deliveries sorted by date descending."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["items"]) == 2

        # Verify sorted by date descending (most recent first)
        assert data["items"][0]["dateLivraison"] == "2025-02-15"
        assert data["items"][1]["dateLivraison"] == "2025-01-15"

    async def test_list_livraisons_response_format(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test response format contains all expected fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]
        livraison1 = livraison_with_data["livraison1"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()

        # Find livraison1 in response
        item = next((i for i in data["items"] if i["id"] == str(livraison1.id)), None)
        assert item is not None
        assert item["pdlId"] == str(pdl.id)
        assert item["dateLivraison"] == "2025-01-15"
        assert item["quantiteLivree"] == 1000.0
        assert item["unit"] == "litre"
        assert item["cout"] == 1250.50
        assert item["stockAvantLivraison"] == 200.0
        assert "createdAt" in item
        assert "updatedAt" in item
        # Factory rows get the DB default source; no entry author recorded
        assert item["source"] == "manuelle"
        assert item["saisieUserId"] is None
        assert item["saisieUserName"] is None
        assert item["saisieAt"] is None

    async def test_list_annuelles_returns_annual_aggregations(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """The dedicated endpoint returns annual delivery aggregations."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl/annuelles"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] > 0

        aggregation_2025 = next((a for a in data["items"] if a["annee"] == 2025), None)
        assert aggregation_2025 is not None
        assert aggregation_2025["quantite"] == 1800.0
        assert aggregation_2025["nombreLivraisons"] == 2
        assert "cout" not in aggregation_2025
        assert aggregation_2025["statut"] == "renseignee"

    async def test_list_annuelles_empty_pdl_exposes_years_from_2021(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL without deliveries still exposes every year from 2021 to the
        current year, with zero quantity and delivery count."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl/annuelles"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        annee_courante = date.today().year
        assert [a["annee"] for a in data["items"]] == list(
            range(2021, annee_courante + 1)
        )
        assert data["total"] == annee_courante - 2021 + 1
        for aggregation in data["items"]:
            assert aggregation["quantite"] == 0.0
            assert aggregation["nombreLivraisons"] == 0
        assert data["items"][0]["statut"] == "aucune_livraison"
        assert data["items"][-1]["statut"] == "annee_en_cours"

    async def test_list_livraisons_missing_pdl_id(self, authenticated_async_client):
        """Test listing without pdlId returns 422 validation error."""
        response = await authenticated_async_client.get(build_api_url("livraisons-pdl"))

        assert response.status_code == 422


class TestListLivraisonsPagination:
    """Tests for GET /livraisons_pdl with pagination."""

    async def test_list_livraisons_paginated_response_format(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test that adding page param returns PaginatedResponse format."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 1},
        )

        assert response.status_code == 200
        data = response.json()

        # Check paginated response fields
        assert "items" in data
        assert "total" in data
        assert "page" in data
        assert "pageSize" in data
        assert "totalPages" in data

        assert data["page"] == 1
        assert data["pageSize"] == 50  # default
        assert data["total"] == 2
        assert data["totalPages"] == 1

    async def test_list_livraisons_custom_page_size(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test pagination with custom pageSize."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 1, "pageSize": 1},
        )

        assert response.status_code == 200
        data = response.json()

        assert data["page"] == 1
        assert data["pageSize"] == 1
        assert data["total"] == 2
        assert data["totalPages"] == 2
        assert len(data["items"]) == 1
        # First item should be most recent (sorted by date DESC)
        assert data["items"][0]["dateLivraison"] == "2025-02-15"

    async def test_list_livraisons_page_navigation(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test navigating between pages."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        # Get page 1
        response_page1 = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 1, "pageSize": 1},
        )
        assert response_page1.status_code == 200
        data_page1 = response_page1.json()

        # Get page 2
        response_page2 = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 2, "pageSize": 1},
        )
        assert response_page2.status_code == 200
        data_page2 = response_page2.json()

        # Verify different items on each page
        assert data_page1["items"][0]["dateLivraison"] == "2025-02-15"
        assert data_page2["items"][0]["dateLivraison"] == "2025-01-15"
        assert data_page1["page"] == 1
        assert data_page2["page"] == 2

    async def test_list_livraisons_empty_page(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test requesting a page beyond available data returns empty items."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 10, "pageSize": 50},
        )

        assert response.status_code == 200
        data = response.json()

        assert data["items"] == []
        assert data["total"] == 2
        assert data["page"] == 10
        assert data["totalPages"] == 1

    async def test_list_livraisons_invalid_page_zero(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test page=0 returns 422 validation error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 0},
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "ctx": {"ge": 1},
                    "input": "0",
                    "loc": ["query", "page"],
                    "msg": "Input should be greater than or equal to 1",
                    "type": "greater_than_equal",
                }
            ]
        }

    async def test_list_livraisons_invalid_page_size_too_large(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test pageSize > 100 returns 422 validation error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id), "page": 1, "pageSize": 101},
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "ctx": {"le": 100},
                    "input": "101",
                    "loc": ["query", "pageSize"],
                    "msg": "Input should be less than or equal to 100",
                    "type": "less_than_equal",
                }
            ]
        }


class TestGetLivraison:
    """Tests for GET /livraisons-pdl/{id} (get single delivery)."""

    async def test_get_livraison_success(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test getting a single delivery by ID."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(livraison.id)
        assert data["pdlId"] == str(pdl.id)
        assert data["dateLivraison"] == "2025-01-15"
        assert data["quantiteLivree"] == 1000.0
        assert data["unit"] == "litre"
        assert data["cout"] == 1250.50
        assert data["stockAvantLivraison"] == 200.0

    async def test_get_livraison_access_denied(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test getting a single delivery by ID."""

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.get(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )

        assert response.status_code == 404
        data = response.json()
        assert data["name"] == "ResourceAccessDeniedError"

    async def test_get_livraison_not_found(
        self, integration_db_session, authenticated_async_client
    ):
        """Test getting non-existent delivery returns 404."""
        fake_id = uuid4()

        response = await authenticated_async_client.get(
            build_api_url(f"livraisons-pdl/{fake_id}")
        )

        assert response.status_code == 404
        data = response.json()
        assert data["name"] == "LivraisonNotFoundError"


class TestCreateLivraison:
    """Tests for POST /livraisons_pdl (create delivery)."""

    async def test_create_livraison_empty_body_returns_422(
        self, authenticated_async_client
    ):
        """An empty body is a validation error, never a 500."""
        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl")
        )

        assert response.status_code == 422

    async def test_create_livraison_non_object_body_returns_422(
        self, authenticated_async_client
    ):
        """A JSON array body is a validation error, never a 500."""
        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=[],
        )

        assert response.status_code == 422

    async def test_create_livraison_success(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating a delivery with all fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "unit": "litre",
            "cout": 1875.00,
            "stockAvantLivraison": 100.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["pdlId"] == str(pdl.id)
        assert data["dateLivraison"] == "2025-03-01"
        assert data["quantiteLivree"] == 1500.0
        assert data["unit"] == "litre"
        assert data["cout"] == 1875.00
        assert data["stockAvantLivraison"] == 100.0
        assert "id" in data
        assert "createdAt" in data
        assert "updatedAt" in data
        # Source and entry author are set server-side and denormalized
        assert data["source"] == "manuelle"
        assert data["saisieUserId"] == str(new_user.id)
        assert data["saisieUserName"] is not None
        assert data["saisieAt"] is not None

    async def test_create_livraison_without_unit_inherits_from_pdl(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating without unit uses PDL's default unit."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["unit"] == "litre"  # Inherited from PDL

    async def test_create_livraison_without_cost(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating a delivery without the optional cost."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "unit": "litre",
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["quantiteLivree"] == 1500.0
        assert data["cout"] is None

    async def test_create_livraison_with_kwh_unit(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating with alternative kWh unit for fioul."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 15000.0,
            "unit": "kwh",
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["unit"] == "kwh"

    async def test_create_livraison_pdl_not_found(self, authenticated_async_client):
        """Test creating for non-existent PDL returns 422 (permission check fails)."""
        fake_pdl_id = uuid4()

        payload = {
            "pdlId": str(fake_pdl_id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "loc": ["body", "pdlId"],
                    "msg": f"Aucun PDL trouvé avec l'id {fake_pdl_id}",
                    "type": "value_error.authorization",
                }
            ]
        }

    async def test_create_livraison_pdl_not_off_network(
        self, integration_db_session, authenticated_async_client, new_user
    ):
        """Test creating for non off-network PDL returns 400."""
        # Create electricite PDL (not off-network)
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(session=integration_db_session, op_id=op.id)
        pdl_elec = await PDLElectriciteFactory.create(
            session=integration_db_session,
            op=op,
        )

        payload = {
            "pdlId": str(pdl_elec.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "PDLNotOffNetworkError"

    async def test_create_livraison_invalid_unit(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating with invalid unit for energy type returns 400."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1500.0,
            "unit": "stere",  # Invalid for fioul
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "InvalidUnitForEnergyTypeError"

    async def test_create_livraison_validation_quantity_negative(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating with negative quantity returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": -100.0,
            "cout": 1875.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 422

    async def test_create_livraison_validation_cost_zero(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating with zero cost returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-03-01",
            "quantiteLivree": 1000.0,
            "cout": 0.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("livraisons-pdl"),
            json=payload,
        )

        assert response.status_code == 422


class TestReplaceLivraison:
    """Tests for PUT /livraisons-pdl/{id} (replace delivery)."""

    async def test_replace_livraison_success(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing a delivery completely."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "litre",
            "cout": 1500.00,
            "stockAvantLivraison": 250.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(livraison.id)
        assert data["dateLivraison"] == "2025-01-20"
        assert data["quantiteLivree"] == 1200.0
        assert data["cout"] == 1500.00
        assert data["stockAvantLivraison"] == 250.0
        # saisie_* is frozen at creation: replacing does not claim authorship
        assert data["source"] == "manuelle"
        assert data["saisieUserId"] is None
        assert data["saisieUserName"] is None
        assert data["saisieAt"] is None

    async def test_replace_livraison_clear_cost(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing without cost clears the previously stored value."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "litre",
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(livraison.id)
        assert data["cout"] is None

    async def test_replace_livraison_set_cost_after_empty(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing an empty cost with a value stores it."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "litre",
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )
        assert response.status_code == 200
        assert response.json()["cout"] is None

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json={**payload, "cout": 1500.00},
        )

        assert response.status_code == 200
        assert response.json()["cout"] == 1500.00

    async def test_replace_livraison_access_denied(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing a delivery completely."""
        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "litre",
            "cout": 1500.00,
            "stockAvantLivraison": 250.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 404
        assert response.json()["name"] == "ResourceAccessDeniedError"

    async def test_replace_livraison_not_found(
        self, livraison_hierarchy, authenticated_async_client
    ):
        """Test replacing non-existent delivery returns 404."""
        fake_id = uuid4()
        pdl = livraison_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "litre",
            "cout": 1500.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{fake_id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_replace_livraison_invalid_unit(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing with invalid unit returns 400."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "dateLivraison": "2025-01-20",
            "quantiteLivree": 1200.0,
            "unit": "stere",  # Invalid for fioul
            "cout": 1500.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "InvalidUnitForEnergyTypeError"

    async def test_replace_livraison_unknown_pdl_returns_422(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An unknown pdlId is refused by the body authorization (422)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json={
                "pdlId": str(uuid4()),
                "dateLivraison": "2025-01-20",
                "quantiteLivree": 1200.0,
                "unit": "litre",
            },
        )

        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "pdlId"]

    async def test_replace_livraison_empty_body_returns_422(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An empty body is a validation error, never a 500."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )

        assert response.status_code == 422

    async def test_replace_livraison_non_object_body_returns_422(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A JSON array body is a validation error, never a 500."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=[],
        )

        assert response.status_code == 422

    async def test_replace_livraison_cross_op_pdl_rejected(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An editor of OP A cannot re-point one of its deliveries onto OP B's PDL.

        Regression test for the cross-tenant write: the body's pdlId used to
        be trusted as-is, so a write-permitted user of one OP could inject an
        arbitrary delivery into any other OP's PDL.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        victim_op = await OrganismePublicFactory.create(session=integration_db_session)
        victim_pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=victim_op,
            type_energie=EnergyTypeEnum.fioul_domestique.value,
            unit="litre",
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json={
                "pdlId": str(victim_pdl.id),
                "dateLivraison": "2025-03-01",
                "quantiteLivree": 1200.0,
                "unit": "litre",
                "cout": 1500.00,
            },
        )

        # Same 422 as POSTing a PDL the caller does not administer
        assert response.status_code == 422
        await integration_db_session.refresh(livraison)
        assert livraison.pdl_id == pdl.id
        assert livraison.date_livraison == date(2025, 1, 15)
        assert livraison.quantite_livree == 1000.0

    async def test_replace_livraison_cross_op_pdl_rejected_with_roles_on_both(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A user writing on both OPs still cannot move a delivery across OPs.

        The controller authorizes the body's PDL, which passes here; the
        service invariant must keep the row attached to its own OP.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        victim_op = await OrganismePublicFactory.create(session=integration_db_session)
        victim_pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=victim_op,
            type_energie=EnergyTypeEnum.fioul_domestique.value,
            unit="litre",
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=victim_op,
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json={
                "pdlId": str(victim_pdl.id),
                "dateLivraison": "2025-03-01",
                "quantiteLivree": 1200.0,
                "unit": "litre",
                "cout": 1500.00,
            },
        )

        assert response.status_code == 404
        assert response.json()["name"] == "PDLNotFoundError"
        await integration_db_session.refresh(livraison)
        assert livraison.pdl_id == pdl.id
        assert livraison.quantite_livree == 1000.0

    async def test_replace_livraison_same_op_other_pdl_succeeds(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Moving a delivery to another PDL of the same OP stays allowed."""
        op = livraison_with_data["op"]
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        other_pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=op,
            type_energie=EnergyTypeEnum.fioul_domestique.value,
            unit="litre",
        )

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.put(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json={
                "pdlId": str(other_pdl.id),
                "dateLivraison": "2025-01-20",
                "quantiteLivree": 1200.0,
                "unit": "litre",
                "cout": 1500.00,
            },
        )

        assert response.status_code == 200
        assert response.json()["pdlId"] == str(other_pdl.id)


class TestUpdateDateLivraison:
    """Tests for PATCH /livraisons-pdl/{id} (partial update delivery)."""

    async def test_update_date_livraison_single_field(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating only one field."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        payload = {"quantiteLivree": 1100.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["quantiteLivree"] == 1100.0
        # Other fields unchanged
        assert data["cout"] == 1250.50
        assert data["dateLivraison"] == "2025-01-15"
        # saisie_* is frozen at creation: patching does not claim authorship
        assert data["source"] == "manuelle"
        assert data["saisieUserId"] is None
        assert data["saisieUserName"] is None
        assert data["saisieAt"] is None

    async def test_update_date_livraison_multiple_fields(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating multiple fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        payload = {
            "quantiteLivree": 1100.0,
            "cout": 1375.00,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["quantiteLivree"] == 1100.0
        assert data["cout"] == 1375.00

    async def test_update_date_livraison_not_found(self, authenticated_async_client):
        """Test updating non-existent delivery returns 404."""
        fake_id = uuid4()

        payload = {"quantiteLivree": 1100.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{fake_id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_update_date_livraison_access_denied(
        self, livraison_with_data, authenticated_async_client
    ):
        """Test updating non-existent delivery returns 404."""
        livraison = livraison_with_data["livraison1"]

        payload = {"quantiteLivree": 1100.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_update_date_livraison_invalid_unit(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating with invalid unit returns 400."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        payload = {"unit": "stere"}  # Invalid for fioul

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "InvalidUnitForEnergyTypeError"

    async def test_update_date_livraison_change_unit_to_kwh(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating unit to valid alternative (kWh for fioul)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        payload = {"unit": "kwh"}

        response = await authenticated_async_client.patch(
            build_api_url(f"livraisons-pdl/{livraison.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["unit"] == "kwh"


class TestDeleteLivraison:
    """Tests for DELETE /livraisons-pdl/{id} (delete single delivery)."""

    async def test_delete_livraison_success(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test deleting a delivery returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.delete(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )

        assert response.status_code == 204

        # Verify deleted
        get_response = await authenticated_async_client.get(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )
        assert get_response.status_code == 404

    async def test_delete_livraison_access_denied(
        self, livraison_with_data, authenticated_async_client
    ):
        """Test deleting a delivery returns 204."""
        livraison = livraison_with_data["livraison1"]

        response = await authenticated_async_client.delete(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )

        assert response.status_code == 404

    async def test_delete_livraison_not_found(self, authenticated_async_client):
        """Test deleting non-existent delivery returns 404."""
        fake_id = uuid4()

        response = await authenticated_async_client.delete(
            build_api_url(f"livraisons-pdl/{fake_id}")
        )

        assert response.status_code == 404


class TestDeleteLivraisonsByPdl:
    """Tests for DELETE /livraisons_pdl (bulk delete by PDL)."""

    async def test_delete_livraisons_by_pdl_success(
        self,
        livraison_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test bulk deleting all deliveries for a PDL returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_with_data["pdl"]

        response = await authenticated_async_client.delete(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

        # Verify all deleted
        list_response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 0

    async def test_delete_livraisons_by_pdl_empty(
        self,
        livraison_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test bulk deleting when no deliveries exist still returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = livraison_hierarchy["pdl"]

        response = await authenticated_async_client.delete(
            build_api_url("livraisons-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

    async def test_delete_livraisons_by_pdl_missing_pdl_id(
        self, authenticated_async_client
    ):
        """Test bulk delete without pdlId returns 422."""
        response = await authenticated_async_client.delete(
            build_api_url("livraisons-pdl")
        )

        assert response.status_code == 422


class TestLivraisonKwh:
    """quantiteKwh / facteurKwh on delivery rows."""

    async def test_get_and_list_expose_the_rate_and_the_kwh(
        self,
        livraison_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """
        GIVEN a 1 000 L fioul delivery
        WHEN read alone and in the PDL list
        THEN facteurKwh is 9,97 and quantiteKwh 9 970 on both
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=livraison_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        livraison = livraison_with_data["livraison1"]
        pdl = livraison_with_data["pdl"]

        single = await authenticated_async_client.get(
            build_api_url(f"livraisons-pdl/{livraison.id}")
        )
        listed = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"), params={"pdlId": str(pdl.id)}
        )

        assert single.status_code == 200, single.content
        assert single.json()["facteurKwh"] == 9.97
        assert single.json()["quantiteKwh"] == 9970.0

        assert listed.status_code == 200, listed.content
        by_id = {item["id"]: item for item in listed.json()["items"]}
        assert by_id[str(livraison.id)]["quantiteKwh"] == 9970.0
        assert by_id[str(livraison_with_data["livraison2"].id)]["quantiteKwh"] == 7976.0
        assert {item["facteurKwh"] for item in by_id.values()} == {9.97}
