"""Integration tests for vehicle consumption API endpoints - Wide table design.

Tests all CRUD operations with authentication and database interactions.
Covers the new wide table architecture with 4 energies in single record.
"""

from httpx import AsyncClient

from app.enums.role import RoleEnum

from tests.factory.consommation_vehicule import ConsommationVehiculeFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestCreateConsommationVehicule:
    """Test suite for POST /consommation-vehicule (create/upsert)."""

    async def test_create_with_all_energies(
        self,
        integration_db_session,
        authenticated_async_client: AsyncClient,
        new_user,
    ):
        """Test: Create vehicle consumption with all 4 energies.

        GIVEN: Valid payload with all 4 energies
        WHEN: POST /consommation-vehicule
        THEN: Returns 201 with complete record including all energies
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
            "essence": {"valeur": 1000.0, "unit": "litre", "nombreVehicules": 10},
            "diesel": {"valeur": 1500.0, "unit": "litre", "nombreVehicules": 12},
            "gaz": {"valeur": 300.0, "unit": "litre", "nombreVehicules": 4},
            "electrique": {"valeur": 5000.0, "unit": "kwh", "nombreVehicules": 8},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 201
        data = response.json()
        assert data["opId"] == op.id
        assert data["annee"] == 2024

        # Verify all 4 energies are present
        assert data["essence"]["valeur"] == 1000.0
        assert data["essence"]["unit"] == "litre"
        assert data["essence"]["nombreVehicules"] == 10

        assert data["diesel"]["valeur"] == 1500.0
        assert data["diesel"]["unit"] == "litre"
        assert data["diesel"]["nombreVehicules"] == 12

        assert data["gaz"]["valeur"] == 300.0
        assert data["gaz"]["unit"] == "litre"
        assert data["gaz"]["nombreVehicules"] == 4

        assert data["electrique"]["valeur"] == 5000.0
        assert data["electrique"]["unit"] == "kwh"
        assert data["electrique"]["nombreVehicules"] == 8

        # Verify kWh fields are NOT in response (hidden for D2E)
        assert "kwh" not in data["essence"]
        assert "kwh" not in data["diesel"]
        assert "kwh" not in data["gaz"]
        assert "kwh" not in data["electrique"]
        assert "consommationKwhTotale" not in data

    async def test_create_with_defaults(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Create with minimal payload (defaults applied).

        GIVEN: Only opId and annee (all energies use defaults)
        WHEN: POST /consommation-vehicule
        THEN: Returns 201 with all energies at 0
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 201
        data = response.json()

        # All energies should be 0 (defaults)
        assert data["essence"]["valeur"] == 0.0
        assert data["diesel"]["valeur"] == 0.0
        assert data["gaz"]["valeur"] == 0.0
        assert data["electrique"]["valeur"] == 0.0

    async def test_create_partial_energies(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Create with only some energies provided.

        GIVEN: Only diesel and electrique provided
        WHEN: POST /consommation-vehicule
        THEN: Returns 201, provided energies have values, others at 0
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
            "diesel": {"valeur": 2000.0, "unit": "litre", "nombreVehicules": 15},
            "electrique": {"valeur": 8000.0, "unit": "kwh", "nombreVehicules": 5},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 201
        data = response.json()

        # Provided energies have values
        assert data["diesel"]["valeur"] == 2000.0
        assert data["electrique"]["valeur"] == 8000.0

        # Non-provided energies at 0
        assert data["essence"]["valeur"] == 0.0
        assert data["gaz"]["valeur"] == 0.0

    async def test_upsert_replaces_existing(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Create with same (op_id, annee) replaces existing record.

        GIVEN: Existing consumption for (test_op, 2023)
        WHEN: POST with same (op_id, annee) but different values
        THEN: Returns 201, old record deleted, new record created
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption for 2023
        _ = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2023,  # Same year as existing
            "essence": {"valeur": 9999.0, "unit": "litre", "nombreVehicules": 99},
            "diesel": {"valeur": 0, "unit": "litre", "nombreVehicules": 0},
            "gaz": {"valeur": 0, "unit": "litre", "nombreVehicules": 0},
            "electrique": {"valeur": 0, "unit": "kwh", "nombreVehicules": 0},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 201
        data = response.json()

        # New values, not old ones
        assert data["essence"]["valeur"] == 9999.0
        assert data["essence"]["nombreVehicules"] == 99

    async def test_create_electric_only(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Create with only electric vehicles.

        GIVEN: Only electrique provided, others at 0
        WHEN: POST /consommation-vehicule
        THEN: Returns 201 with electric-only record
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
            "electrique": {"valeur": 15000.0, "unit": "kwh", "nombreVehicules": 20},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 201
        data = response.json()
        assert data["electrique"]["valeur"] == 15000.0
        assert data["essence"]["valeur"] == 0.0
        assert data["diesel"]["valeur"] == 0.0
        assert data["gaz"]["valeur"] == 0.0

    async def test_create_invalid_electrique_with_litre(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Electric vehicles cannot use 'litre' unit.

        GIVEN: Electrique with unit=litre (invalid)
        WHEN: POST /consommation-vehicule
        THEN: Returns 422 validation error
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
            "electrique": {"valeur": 5000.0, "unit": "litre", "nombreVehicules": 5},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422

    async def test_create_invalid_negative_values(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Negative values are rejected.

        GIVEN: Negative valeur or nombreVehicules
        WHEN: POST /consommation-vehicule
        THEN: Returns 422 validation error
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2024,
            "essence": {"valeur": -100.0, "unit": "litre", "nombreVehicules": 10},
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422

    async def test_create_invalid_annee_too_old(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Year before 2021 is rejected.

        GIVEN: annee < 2021
        WHEN: POST /consommation-vehicule
        THEN: Returns 422 validation error
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        payload = {
            "opId": op.id,
            "annee": 2020,  # Too old
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422

    async def test_create_without_write_permission(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: User without permission cannot create.

        GIVEN: OP without UserRole for authenticated user
        WHEN: POST /consommation-vehicule
        THEN: Returns 422 Unprocessable Entity (body validation error)
        """
        # Setup: Create test_op WITHOUT UserRole (user has no permissions)
        test_op = await OrganismePublicFactory.create(session=integration_db_session)

        # GIVEN
        payload = {
            "opId": test_op.id,
            "annee": 2024,
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("/consommations-vehicules"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422
        data = response.json()
        assert data["detail"][0]["loc"] == ["body", "opId"]
        assert test_op.id in data["detail"][0]["msg"]
        assert data["detail"][0]["type"] == "value_error.authorization"


class TestListConsommationVehicule:
    """Test suite for GET /consommation-vehicule (list with filters)."""

    async def test_list_by_op_all_years(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: List all consumptions for an OP.

        GIVEN: Multiple consumption records for test_op
        WHEN: GET /consommation-vehicule?opId=X
        THEN: Returns 200 with all records for that OP
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN - Create multiple records
        await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2023
        )
        await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2024
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"/consommations-vehicules?opId={op.id}")
        )

        # THEN
        assert response.status_code == 200
        result = response.json()
        assert result["total"] == 2
        data = result["items"]
        assert len(data) == 2
        assert all(item["opId"] == op.id for item in data)

    async def test_list_by_op_and_year(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: List consumption for specific OP and year.

        GIVEN: Multiple records for different years
        WHEN: GET /consommation-vehicule?opId=X&annee=2023
        THEN: Returns 200 with only 2023 record
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2023
        )
        await ConsommationVehiculeFactory.create(
            session=integration_db_session, op_id=op.id, annee=2024
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"/consommations-vehicules?opId={op.id}&annee=2023")
        )

        # THEN
        assert response.status_code == 200
        result = response.json()
        assert result["total"] == 1
        data = result["items"]
        assert len(data) == 1
        assert data[0]["annee"] == 2023

    async def test_list_empty_result(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: List returns empty array when no records found.

        GIVEN: No consumption records for test_op
        WHEN: GET /consommation-vehicule?opId=X
        THEN: Returns 200 with empty array
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"/consommations-vehicules?opId={op.id}")
        )

        # THEN
        assert response.status_code == 200
        result = response.json()
        assert result["total"] == 0
        assert result["items"] == []

    async def test_list_without_read_permission(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: User without permission cannot list.

        GIVEN: OP without UserRole for authenticated user
        WHEN: GET /consommation-vehicule?opId=X
        THEN: Returns 422 Unprocessable Entity (query authorization error)
        """
        # Setup: Create test_op WITHOUT UserRole (user has no permissions)
        test_op = await OrganismePublicFactory.create(session=integration_db_session)

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"/consommations-vehicules?opId={test_op.id}")
        )

        # THEN - authorize() returns 422 for query params (body/query → 422)
        assert response.status_code == 422


class TestPatchConsommationVehicule:
    """Test suite for PATCH /consommation-vehicule/{id} (partial update)."""

    async def test_patch_one_energy(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Partial update of single energy.

        GIVEN: Existing consumption with all energies
        WHEN: PATCH with only essence updated
        THEN: Returns 200, essence updated, others unchanged
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        original_diesel_valeur = existing_consumption.diesel_valeur
        payload = {
            "essence": {"valeur": 2000.0, "unit": "litre", "nombreVehicules": 20}
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 200
        data = response.json()

        # Updated energy
        assert data["essence"]["valeur"] == 2000.0
        assert data["essence"]["nombreVehicules"] == 20

        # Unchanged energies
        assert data["diesel"]["valeur"] == original_diesel_valeur

    async def test_patch_multiple_energies(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Partial update of multiple energies.

        GIVEN: Existing consumption
        WHEN: PATCH with essence and diesel updated
        THEN: Returns 200, both updated, others unchanged
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        payload = {
            "essence": {"valeur": 3000.0, "unit": "litre", "nombreVehicules": 30},
            "diesel": {"valeur": 4000.0, "unit": "litre", "nombreVehicules": 40},
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 200
        data = response.json()
        assert data["essence"]["valeur"] == 3000.0
        assert data["diesel"]["valeur"] == 4000.0

    async def test_patch_electric_to_kwh(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Update electric consumption.

        GIVEN: Existing consumption
        WHEN: PATCH electrique only
        THEN: Returns 200 with updated electrique
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        payload = {
            "electrique": {"valeur": 10000.0, "unit": "kwh", "nombreVehicules": 15}
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 200
        data = response.json()
        assert data["electrique"]["valeur"] == 10000.0
        assert data["electrique"]["nombreVehicules"] == 15

    async def test_patch_invalid_no_energy(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: PATCH requires at least one energy.

        GIVEN: Empty payload (no energies)
        WHEN: PATCH /consommation-vehicule/{id}
        THEN: Returns 422 validation error
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        payload = {}

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422

    async def test_patch_invalid_electrique_with_litre(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Electric cannot use litre unit in PATCH.

        GIVEN: Electrique with unit=litre
        WHEN: PATCH /consommation-vehicule/{id}
        THEN: Returns 422 validation error
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # GIVEN
        payload = {
            "electrique": {"valeur": 5000.0, "unit": "litre", "nombreVehicules": 5}
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 422

    async def test_patch_not_found(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: PATCH non-existent record returns 404.

        GIVEN: Non-existent consumption ID
        WHEN: PATCH /consommation-vehicule/{fake_id}
        THEN: Returns 404 Not Found
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        fake_id = "00000000-0000-0000-0000-000000000000"
        payload = {
            "essence": {"valeur": 1000.0, "unit": "litre", "nombreVehicules": 10}
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{fake_id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 404

    async def test_patch_without_write_permission(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: User without permission cannot patch.

        GIVEN: OP without UserRole for authenticated user
        WHEN: PATCH /consommation-vehicule/{id}
        THEN: Returns 404 Not Found (security by obscurity)
        """
        # Setup: Create test_op WITHOUT UserRole (user has no permissions)
        test_op = await OrganismePublicFactory.create(session=integration_db_session)

        # Create consumption for test_op (but user has no access)
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=test_op.id,
            annee=2023,
        )

        # GIVEN
        payload = {
            "essence": {"valeur": 1000.0, "unit": "litre", "nombreVehicules": 10}
        }

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}"),
            json=payload,
        )

        # THEN
        assert response.status_code == 404


class TestDeleteConsommationVehicule:
    """Test suite for DELETE /consommation-vehicule/{id}."""

    async def test_delete_success(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Delete vehicle consumption.

        GIVEN: Existing consumption record
        WHEN: DELETE /consommation-vehicule/{id}
        THEN: Returns 204 No Content, record deleted
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Create existing consumption
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=op.id,
            annee=2023,
        )

        # WHEN
        response = await authenticated_async_client.delete(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}")
        )

        # THEN
        assert response.status_code == 204

        # Verify deletion
        get_response = await authenticated_async_client.get(
            build_api_url(f"/consommations-vehicules?opId={op.id}&annee=2023")
        )
        result = get_response.json()
        assert result["total"] == 0
        assert result["items"] == []

    async def test_delete_not_found(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: Delete non-existent record returns 404.

        GIVEN: Non-existent consumption ID
        WHEN: DELETE /consommation-vehicule/{fake_id}
        THEN: Returns 404 Not Found
        """
        # Setup: Create OP + UserRole
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # GIVEN
        fake_id = "00000000-0000-0000-0000-000000000000"

        # WHEN
        response = await authenticated_async_client.delete(
            build_api_url(f"/consommations-vehicules/{fake_id}")
        )

        # THEN
        assert response.status_code == 404

    async def test_delete_without_write_permission(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session,
        new_user,
    ):
        """Test: User without permission cannot delete.

        GIVEN: OP without UserRole for authenticated user
        WHEN: DELETE /consommation-vehicule/{id}
        THEN: Returns 404 Not Found (security by obscurity)
        """
        # Setup: Create test_op WITHOUT UserRole (user has no permissions)
        test_op = await OrganismePublicFactory.create(session=integration_db_session)

        # Create consumption for test_op (but user has no access)
        existing_consumption = await ConsommationVehiculeFactory.create(
            session=integration_db_session,
            op_id=test_op.id,
            annee=2023,
        )

        # WHEN
        response = await authenticated_async_client.delete(
            build_api_url(f"/consommations-vehicules/{existing_consumption.id}")
        )

        # THEN
        assert response.status_code == 404
