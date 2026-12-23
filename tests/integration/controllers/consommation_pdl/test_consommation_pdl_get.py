"""Integration tests for GET /consommations-pdl (list and get consumption)."""

from uuid import uuid4

from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestListConsommationsPDL:
    """Tests for GET /consommations-pdl (list consumption records for a PDL)."""

    async def test_list_consommations_pdl_empty(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test listing returns empty list for PDL with no consumption records."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["total"] == 0

    async def test_list_consommations_pdl_success(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test listing returns consumption records sorted by year/month descending."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["items"]) == 2

        # Verify sorted by year/month descending (most recent first)
        assert data["items"][0]["mois"] == 2
        assert data["items"][1]["mois"] == 1

    async def test_list_consommations_pdl_response_format(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test response format contains all expected fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]
        consommation1 = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()

        # Find consommation1 in response
        item = next(
            (i for i in data["items"] if i["id"] == str(consommation1.id)), None
        )
        assert item is not None
        assert item["pdlId"] == str(pdl.id)
        assert item["annee"] == 2025
        assert item["mois"] == 1
        assert item["consommation"] == 1234.56
        assert item["cout"] == 185.50
        assert item["consommationFinale"] == 1234.56
        assert "createdAt" in item
        assert "updatedAt" in item
        # Trace and status fields are always exposed
        assert item["statut"] == "manuelle"
        assert item["motif"] is None
        assert item["motifPrecision"] is None
        assert item["saisieUserId"] is None
        assert item["saisieUserName"] is None
        assert item["saisieAt"] is None
        assert item["selectionUserId"] is None
        assert item["selectionUserName"] is None
        assert item["selectionAt"] is None

    async def test_list_annuelles_returns_annual_aggregations(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """The dedicated endpoint returns annual aggregations for all years."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl/annuelles"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] > 0

        aggregation_2025 = next((a for a in data["items"] if a["annee"] == 2025), None)
        assert aggregation_2025 is not None
        assert aggregation_2025["quantite"] == 2334.56
        assert "cout" not in aggregation_2025
        # 2025 is a past year holding only January and February.
        assert aggregation_2025["statut"] == "donnee_manquante"
        assert aggregation_2025["moisManquants"] == list(range(3, 13))
        assert aggregation_2025["moisEnConflit"] == []

    async def test_list_annuelles_exposes_month_detail_for_every_year(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """moisManquants / moisEnConflit are exposed on every entry, as
        sorted 1-12 integer lists, whatever the statut."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl/annuelles"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        for aggregation in response.json()["items"]:
            assert "moisManquants" in aggregation
            assert "moisEnConflit" in aggregation
            for field in ("moisManquants", "moisEnConflit"):
                months = aggregation[field]
                assert all(isinstance(mois, int) and 1 <= mois <= 12 for mois in months)
                assert months == sorted(months)

    async def test_list_annuelles_exposes_conflict_months(
        self,
        consommation_pdl_with_api_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Unresolved manual/API conflicts are reported at month level, even
        when the year statut is donnee_manquante."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_api_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_api_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl/annuelles"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        aggregation_2025 = next(
            (a for a in response.json()["items"] if a["annee"] == 2025), None
        )
        assert aggregation_2025 is not None
        # January holds a manual entry and a diverging API value.
        assert aggregation_2025["moisEnConflit"] == [1]
        # Both months hold a value; March to December are missing.
        assert aggregation_2025["moisManquants"] == list(range(3, 13))

    async def test_list_resolves_conflict_values(
        self,
        consommation_pdl_with_api_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Unresolved conflicts expose the manual value as the final one."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_api_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_api_data["pdl"]
        conso_mixte = consommation_pdl_with_api_data["conso_mixte"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        item = next((i for i in data["items"] if i["id"] == str(conso_mixte.id)), None)
        assert item is not None
        assert item["statut"] == "conflit"
        assert item["conflit"] is not None
        assert item["consommationFinale"] == 1234.56

    async def test_list_zero_manual_value_is_a_manual_row(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A manual value of 0 is a value: listed as 'manuelle', final 0."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]
        zero_row = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
            consommation=0.0,
            cout=None,
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        item = next((i for i in data["items"] if i["id"] == str(zero_row.id)), None)
        assert item is not None
        assert item["consommation"] == 0.0
        assert item["consommationApi"] is None
        assert item["statut"] == "manuelle"
        assert item["consommationFinale"] == 0.0
        assert item["conflit"] is None

    async def test_list_consommations_pdl_missing_pdl_id(
        self, authenticated_async_client
    ):
        """Test listing without pdlId returns 422 validation error."""
        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl")
        )

        assert response.status_code == 422


class TestListConsommationsPDLPagination:
    """Tests for GET /consommations-pdl with pagination."""

    async def test_list_consommations_pdl_paginated_response_format(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test that adding page param returns PaginatedResponse format."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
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

    async def test_list_consommations_pdl_custom_page_size(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test pagination with custom pageSize."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "page": 1, "pageSize": 1},
        )

        assert response.status_code == 200
        data = response.json()

        assert data["page"] == 1
        assert data["pageSize"] == 1
        assert data["total"] == 2
        assert data["totalPages"] == 2
        assert len(data["items"]) == 1
        # First item should be most recent (sorted by year/month DESC)
        assert data["items"][0]["mois"] == 2

    async def test_list_consommations_pdl_page_navigation(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test navigating between pages."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        # Get page 1
        response_page1 = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "page": 1, "pageSize": 1},
        )
        assert response_page1.status_code == 200
        data_page1 = response_page1.json()

        # Get page 2
        response_page2 = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "page": 2, "pageSize": 1},
        )
        assert response_page2.status_code == 200
        data_page2 = response_page2.json()

        # Verify different items on each page (sorted by year/month DESC)
        assert data_page1["items"][0]["mois"] == 2
        assert data_page2["items"][0]["mois"] == 1
        assert data_page1["page"] == 1
        assert data_page2["page"] == 2

    async def test_list_consommations_pdl_empty_page(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test requesting a page beyond available data returns empty items."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "page": 10, "pageSize": 50},
        )

        assert response.status_code == 200
        data = response.json()

        assert data["items"] == []
        assert data["total"] == 2
        assert data["page"] == 10
        assert data["totalPages"] == 1

    async def test_list_consommations_pdl_invalid_page_zero(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test page=0 returns 422 validation error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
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

    async def test_list_consommations_pdl_invalid_page_size_too_large(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test pageSize > 100 returns 422 validation error."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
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


class TestListConsommationsPDLPeriodFilters:
    """Tests for GET /consommations-pdl with annee/mois filters."""

    async def test_annee_filter_keeps_only_matching_year(
        self,
        consommation_pdl_with_multi_year_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` alone keeps only the records of that year."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_multi_year_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_multi_year_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "annee": 2025},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        returned_ids = {item["id"] for item in data["items"]}
        assert returned_ids == {
            str(consommation_pdl_with_multi_year_data["conso_feb_2025"].id),
            str(consommation_pdl_with_multi_year_data["conso_mar_2025"].id),
        }

    async def test_annee_and_mois_filter_keeps_single_month(
        self,
        consommation_pdl_with_multi_year_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` + `mois` keeps only the record of that month."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_multi_year_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_multi_year_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "annee": 2024, "mois": 12},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert data["items"][0]["id"] == str(
            consommation_pdl_with_multi_year_data["conso_dec_2024"].id
        )

    async def test_ordering_most_recent_first_across_years(
        self,
        consommation_pdl_with_multi_year_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Records are sorted by annee DESC then mois DESC."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_multi_year_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_multi_year_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 3
        periods = [(item["annee"], item["mois"]) for item in data["items"]]
        assert periods == [(2025, 3), (2025, 2), (2024, 12)]

    async def test_mois_without_annee_returns_422(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`mois` without `annee` is rejected by schema validation."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "mois": 6},
        )

        assert response.status_code == 422

    async def test_invalid_annee_format_returns_422(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Non-integer input on `annee` is rejected as 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id), "annee": "not-a-year"},
        )

        assert response.status_code == 422

    async def test_filters_combined_with_pagination(
        self,
        consommation_pdl_with_multi_year_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Total reflects the filtered set, not the raw count for the PDL."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_multi_year_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_multi_year_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "page": 1,
                "pageSize": 1,
            },
        )

        assert response.status_code == 200
        data = response.json()
        # Filter keeps conso_feb_2025 + conso_mar_2025; pagination returns 1 per page.
        assert data["total"] == 2
        assert data["totalPages"] == 2
        assert len(data["items"]) == 1
        # Sorted by year/month DESC, so conso_mar_2025 comes first.
        assert data["items"][0]["id"] == str(
            consommation_pdl_with_multi_year_data["conso_mar_2025"].id
        )


class TestGetConsommationPDL:
    """Tests for GET /consommations-pdl/{id} (get single consumption record)."""

    async def test_get_consommation_pdl_success(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test getting a single consumption record by ID."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(consommation.id)
        assert data["pdlId"] == str(pdl.id)
        assert data["annee"] == 2025
        assert data["mois"] == 1
        assert data["consommation"] == 1234.56
        assert data["cout"] == 185.50

    async def test_get_consommation_pdl_access_denied(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test getting a consumption record without permission returns 404."""
        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 404
        data = response.json()
        assert data["name"] == "ResourceAccessDeniedError"

    async def test_get_consommation_pdl_not_found(self, authenticated_async_client):
        """Test getting non-existent consumption record returns 404."""
        fake_id = uuid4()

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{fake_id}")
        )

        assert response.status_code == 404
        data = response.json()
        assert data["name"] == "ConsommationPDLNotFoundError"


class TestConsommationPDLKwh:
    """quantiteKwh / facteurKwh on consumption rows."""

    async def test_electricity_rows_pass_through(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN stored months of an electricity PDL
        WHEN listed
        THEN facteurKwh is 1 and quantiteKwh equals the effective consumption
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"), params={"pdlId": str(pdl.id)}
        )

        assert response.status_code == 200, response.content
        by_month = {item["mois"]: item for item in response.json()["items"]}
        assert by_month[1]["facteurKwh"] == 1.0
        assert by_month[1]["quantiteKwh"] == 1234.56
        assert by_month[2]["quantiteKwh"] == 1100.0

    async def test_network_gas_rows_are_converted_from_pcs_to_pci(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN a network gas PDL with 1 000 kWh PCS stored in January
        WHEN read alone and in the list
        THEN facteurKwh is 0,90 and quantiteKwh 900
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        gaz = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=consommation_pdl_hierarchy["op"],
            type_energie=EnergyTypeEnum.gaz_naturel.value,
            custom_identifier="PDL_GAZ_001",
        )
        row = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=gaz,
            pdl_id=gaz.id,
            annee=2025,
            mois=1,
            consommation=1000.0,
        )

        single = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{row.id}")
        )
        listed = await authenticated_async_client.get(
            build_api_url("consommations-pdl"), params={"pdlId": str(gaz.id)}
        )

        assert single.status_code == 200, single.content
        assert single.json()["facteurKwh"] == 0.9
        assert single.json()["quantiteKwh"] == 900.0
        assert listed.status_code == 200, listed.content
        assert listed.json()["items"][0]["quantiteKwh"] == 900.0

    async def test_operat_gas_rows_are_not_converted_again(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN a network gas PDL imported from Operat, whose kWh are already final energy
        WHEN its row is read
        THEN facteurKwh is 1 and quantiteKwh equals the stored value
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        gaz = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=consommation_pdl_hierarchy["op"],
            type_energie=EnergyTypeEnum.gaz_naturel.value,
            custom_identifier="PDL_GAZ_OPERAT",
            source="operat",
        )
        row = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=gaz,
            pdl_id=gaz.id,
            annee=2025,
            mois=1,
            consommation=1000.0,
        )

        single = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{row.id}")
        )

        assert single.status_code == 200, single.content
        assert single.json()["facteurKwh"] == 1.0
        assert single.json()["quantiteKwh"] == 1000.0
