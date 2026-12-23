"""Integration tests for public lighting consumption API endpoints."""

from uuid import uuid4

from httpx import AsyncClient

from app.enums.role import RoleEnum

from tests.factory.consommation_eclairage_public import (
    ConsommationEclairagePublicFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestListConsommationEclairagePublic:
    """Tests for GET /consommations-eclairage-public (list consumptions)."""

    async def test_list_consumptions_success(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test listing consumptions with valid data."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create some consumptions with different years
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2022,
        )
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2024,
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eclairage-public"),
            params={"opId": op.id},
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "total" in data
        assert data["total"] == 3

    async def test_list_consumptions_with_year_filter(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test listing consumptions with year filter."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create consumptions for different years
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2024,
        )
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eclairage-public"),
            params={"opId": op.id, "annee": 2024},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert data["items"][0]["annee"] == 2024

    async def test_list_consumptions_empty(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test listing consumptions when none exist."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eclairage-public"),
            params={"opId": op.id},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["total"] == 0


class TestGetConsommationEclairagePublic:
    """Tests for GET /consommations-eclairage-public/{id} (get consumption)."""

    async def test_get_consumption_success(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test getting a consumption by ID."""
        # Setup: Create OP + UserRole + Consumption
        op = await OrganismePublicFactory.create(session=integration_db_session)
        consumption = await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-eclairage-public/{consumption.id}"),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(consumption.id)
        assert data["opId"] == op.id
        assert "nombrePointsLumineux" in data
        assert "donneePointsLumineux" in data

    async def test_get_consumption_not_found(
        self, authenticated_async_client: AsyncClient
    ):
        """Test getting a non-existent consumption."""
        fake_id = uuid4()

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-eclairage-public/{fake_id}"),
        )

        assert response.status_code == 404


class TestCreateConsommationEclairagePublic:
    """Tests for POST /consommations-eclairage-public (create consumption)."""

    async def test_create_consumption_success(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test creating a consumption with all fields."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": op.id,
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-eclairage-public"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["opId"] == op.id
        assert data["annee"] == 2024
        assert data["nombrePointsLumineux"] == 150
        assert data["donneePointsLumineux"] == 250.5
        assert "id" in data
        assert "createdAt" in data
        assert "updatedAt" in data

    async def test_create_consumption_replace_existing(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test that creating with same (op_id, annee) replaces existing."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2024,
            nombre_points_lumineux=100,
            donnee_points_lumineux=200.0,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": op.id,
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-eclairage-public"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["nombrePointsLumineux"] == 150
        assert data["donneePointsLumineux"] == 250.5

    async def test_create_consumption_rounds_donnee_points(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test that donneePointsLumineux is rounded to 2 decimals."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": op.id,
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.123456,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-eclairage-public"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["donneePointsLumineux"] == 250.12

    async def test_create_consumption_validation_year_too_low(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test that year < 2021 returns 422."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": op.id,
            "annee": 2020,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-eclairage-public"),
            json=payload,
        )

        assert response.status_code == 422

    async def test_create_consumption_validation_negative_values(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test that negative values return 422."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": op.id,
            "annee": 2024,
            "nombrePointsLumineux": -10,
            "donneePointsLumineux": 250.5,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-eclairage-public"),
            json=payload,
        )

        assert response.status_code == 422


class TestPatchConsommationEclairagePublic:
    """Tests for PATCH /consommations-eclairage-public/{id} (update consumption)."""

    async def test_patch_consumption_success(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test patching a consumption."""
        # Setup: Create OP + UserRole + Consumption
        op = await OrganismePublicFactory.create(session=integration_db_session)
        consumption = await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
            nombre_points_lumineux=100,
            donnee_points_lumineux=200.0,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "nombrePointsLumineux": 150,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-eclairage-public/{consumption.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["nombrePointsLumineux"] == 150
        assert data["donneePointsLumineux"] == 200.0  # Unchanged

    async def test_patch_consumption_no_fields_returns_422(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test that patching with no fields returns 422."""
        # Setup: Create OP + UserRole + Consumption
        op = await OrganismePublicFactory.create(session=integration_db_session)
        consumption = await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-eclairage-public/{consumption.id}"),
            json=payload,
        )

        assert response.status_code == 422


class TestDeleteConsommationEclairagePublic:
    """Tests for DELETE /consommations-eclairage-public/{id} (delete consumption)."""

    async def test_delete_consumption_success(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test deleting a consumption."""
        # Setup: Create OP + UserRole + Consumption
        op = await OrganismePublicFactory.create(session=integration_db_session)
        consumption = await ConsommationEclairagePublicFactory.create(
            session=integration_db_session,
            op_id=op.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-eclairage-public/{consumption.id}"),
        )

        assert response.status_code == 204

    async def test_delete_consumption_not_found(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test deleting a non-existent consumption."""
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        fake_id = uuid4()

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-eclairage-public/{fake_id}"),
        )

        assert response.status_code == 404
