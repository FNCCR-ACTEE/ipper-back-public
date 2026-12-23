"""Integration tests for DELETE /consommations-pdl (delete consumption)."""

from uuid import uuid4

from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
)
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestDeleteConsommationPDL:
    """Tests for DELETE /consommations-pdl/{id} (delete single consumption record)."""

    async def test_delete_consommation_pdl_success(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test deleting a consumption record returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 204

        # Verify deleted
        get_response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )
        assert get_response.status_code == 404

    async def test_delete_row_with_api_value_returns_409(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A telemetered value is never deleted: the row is kept as is."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]
        row = await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=6,
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-pdl/{row.id}")
        )

        assert response.status_code == 409
        assert response.json()["name"] == "ConsommationPDLApiNonSupprimableError"

        get_response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{row.id}")
        )
        assert get_response.status_code == 200
        assert get_response.json()["consommation"] == 1234.56
        assert get_response.json()["consommationApi"] == 1300.0

    async def test_delete_consommation_pdl_access_denied(
        self, consommation_pdl_with_data, authenticated_async_client
    ):
        """Test deleting without permission returns 404."""
        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 404

    async def test_delete_consommation_pdl_not_found(self, authenticated_async_client):
        """Test deleting non-existent consumption record returns 404."""
        fake_id = uuid4()

        response = await authenticated_async_client.delete(
            build_api_url(f"consommations-pdl/{fake_id}")
        )

        assert response.status_code == 404


class TestDeleteConsommationsPDLByPDL:
    """Tests for DELETE /consommations-pdl (bulk delete by PDL)."""

    async def test_delete_consommations_pdl_by_pdl_success(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test bulk deleting all consumption records for a PDL returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.delete(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

        # Verify all deleted
        list_response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 0

    async def test_delete_consommations_pdl_by_pdl_empty(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test bulk deleting when no consumption records exist still returns 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.delete(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

    async def test_delete_consommations_pdl_by_pdl_missing_pdl_id(
        self, authenticated_async_client
    ):
        """Test bulk delete without pdlId returns 422."""
        response = await authenticated_async_client.delete(
            build_api_url("consommations-pdl")
        )

        assert response.status_code == 422

    async def test_bulk_delete_preserves_telemetered_rows(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Bulk delete removes only what the single-row endpoint would allow.

        A telemetered value is never deleted by users, whether the row is
        API-only or mixed (manual correction on top of an API value).
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        api_only = await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=6,
        )
        mixte = await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=7,
        )

        response = await authenticated_async_client.delete(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

        # The two manual-only rows are gone, the telemetered ones remain
        list_response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 2
        remaining = {item["id"] for item in list_response.json()["items"]}
        assert remaining == {str(api_only.id), str(mixte.id)}

        # The mixed row keeps its manual correction untouched
        mixte_response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{mixte.id}")
        )
        assert mixte_response.status_code == 200
        assert mixte_response.json()["consommation"] == 1234.56
        assert mixte_response.json()["consommationApi"] == 1300.0

    async def test_bulk_delete_with_only_telemetered_rows_deletes_nothing(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL holding only telemetered rows keeps them all, still 204."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        _ = await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
        )

        response = await authenticated_async_client.delete(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 204

        list_response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 1
