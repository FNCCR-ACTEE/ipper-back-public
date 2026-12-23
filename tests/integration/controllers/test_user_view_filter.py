"""Integration tests for user view filter endpoints."""

from uuid import uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic
from app.models.user import User

from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestUserViewFilterIntegration:
    """Integration tests for user view filter feature."""

    @pytest.mark.asyncio
    async def test_complete_crud_workflow(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test complete CRUD workflow for view filters.

        Scenario:
        1. Create a user (from fixture) and OP
        2. Create a view filter
        3. Get the view filter
        4. List all view filters
        5. Update the view filter
        6. Delete the view filter
        7. Verify deletion
        """
        user: User = user_token["user"]

        # Step 1: Create an OP
        op = OrganismePublic(
            id="123456789",
            nom="Commune de Test",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Step 2: Create a view filter with various operators
        create_payload = {
            "opId": str(op.id),
            "name": "Sites administratifs vérifiés",
            "icon": "business",
            "filters": {
                "usagePrincipal": {
                    "operator": "in",
                    "value": ["administratif", "ENSEIGNEMENT"],
                },  # in operator
                "surfaceTotale": {"operator": "gte", "value": 500},  # gte operator
                "estVerifie": {"operator": "is", "value": True},  # is operator
                "adresse": {"operator": "is_not_empty"},  # is_not_empty operator
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("/user-view-filters"),
            json=create_payload,
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "Sites administratifs vérifiés"
        assert data["icon"] == "business"
        assert data["userId"] == str(user.id)
        assert data["opId"] == str(op.id)
        filter_id = data["id"]

        # Step 3: Get the specific view filter
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters/{filter_id}")
        )
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == filter_id
        assert data["name"] == "Sites administratifs vérifiés"

        # Step 4: List all view filters for user/op
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters?opId={op.id}")
        )
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["id"] == filter_id

        # Step 5: Update the view filter with different operators
        update_payload = {
            "name": "Sites parisiens avec adresse",
            "icon": "location_city",
            "filters": {
                "commune": {
                    "operator": "contains",
                    "value": "Paris",
                },  # contains operator
                "adresse": {"operator": "is_not_empty"},  # is_not_empty operator
                "surfaceTotale": {"operator": "gte", "value": 1000},  # gte operator
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"/user-view-filters/{filter_id}"),
            json=update_payload,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "Sites parisiens avec adresse"
        assert data["icon"] == "location_city"

        # Step 6: Delete the view filter
        response = await authenticated_async_client.delete(
            build_api_url(f"/user-view-filters/{filter_id}")
        )
        assert response.status_code == 204

        # Step 7: Verify deletion - should return empty list
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters?opId={op.id}")
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 0

    @pytest.mark.asyncio
    async def test_create_duplicate_name_conflict(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test that creating duplicate filter name for same user/op fails."""
        user: User = user_token["user"]

        # Create an OP
        op = OrganismePublic(
            id="987654321",
            nom="Commune Test",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Create first filter
        create_payload = {
            "opId": str(op.id),
            "name": "Duplicate Name",
            "icon": "icon1",
            "filters": {},
        }
        response = await authenticated_async_client.post(
            build_api_url("/user-view-filters"),
            json=create_payload,
        )
        assert response.status_code == 201

        # Try to create second filter with same name
        response = await authenticated_async_client.post(
            build_api_url("/user-view-filters"),
            json=create_payload,
        )
        assert response.status_code == 409  # Conflict

    @pytest.mark.asyncio
    async def test_get_nonexistent_filter(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test getting a filter that doesn't exist."""
        user: User = user_token["user"]

        # Create an OP
        op = OrganismePublic(
            id="111222333",
            nom="Commune Test",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Try to get nonexistent filter
        fake_filter_id = uuid4()
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters/{fake_filter_id}")
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_nonexistent_filter(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test updating a filter that doesn't exist."""
        user: User = user_token["user"]

        # Create an OP
        op = OrganismePublic(
            id="444555666",
            nom="Commune Test",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Try to update nonexistent filter
        fake_filter_id = uuid4()
        update_payload = {"name": "New Name"}
        response = await authenticated_async_client.patch(
            build_api_url(f"/user-view-filters/{fake_filter_id}"),
            json=update_payload,
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_nonexistent_filter(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test deleting a filter that doesn't exist."""
        user: User = user_token["user"]

        # Create an OP
        op = OrganismePublic(
            id="777888999",
            nom="Commune Test",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Try to delete nonexistent filter
        fake_filter_id = uuid4()
        response = await authenticated_async_client.delete(
            build_api_url(f"/user-view-filters/{fake_filter_id}")
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_multiple_filters_per_user_op(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Test creating multiple filters for same user/op with different names."""
        user: User = user_token["user"]

        # Create an OP
        op = OrganismePublic(
            id="123123123",
            nom="Commune Multi",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Create multiple filters demonstrating various operators
        filter_configs = [
            {
                "name": "Sites administratifs vérifiés",
                "icon": "business",
                "filters": {
                    "usagePrincipal": {
                        "operator": "in",
                        "value": ["administratif"],
                    },  # in operator
                    "surfaceTotale": {"operator": "gte", "value": 500},  # gte operator
                    "estVerifie": {"operator": "is", "value": True},  # is operator
                    "adresse": {"operator": "is_not_empty"},  # is_not_empty operator
                },
            },
            {
                "name": "Sites parisiens",
                "icon": "location_city",
                "filters": {
                    "commune": {
                        "operator": "contains",
                        "value": "Paris",
                    },  # contains operator
                    "adresse": {"operator": "is_not_empty"},  # is_not_empty operator
                },
            },
            {
                "name": "PDL actifs avec identifiant",
                "icon": "electric_bolt",
                "filters": {
                    "typeEnergie": {
                        "operator": "in",
                        "value": ["electricite"],
                    },  # in operator
                    "mandatStatus": {
                        "operator": "is_not",
                        "value": "REFUSE",
                    },  # is_not operator
                    "identifiantInterne": {
                        "operator": "is_not_empty"
                    },  # is_not_empty operator
                    "puissanceSouscrite": {
                        "operator": "gte",
                        "value": 9,
                    },  # gte operator
                },
            },
        ]

        for config in filter_configs:
            create_payload = {
                "opId": str(op.id),
                **config,
            }
            response = await authenticated_async_client.post(
                build_api_url("/user-view-filters"),
                json=create_payload,
            )
            assert response.status_code == 201

        # Verify all 3 filters exist
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters?opId={op.id}")
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 3

        # Verify names are different
        names = {f["name"] for f in data}
        assert names == {
            "Sites administratifs vérifiés",
            "Sites parisiens",
            "PDL actifs avec identifiant",
        }

    @pytest.mark.asyncio
    async def test_position_and_hidden(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """Views keep their position and hidden flag and are listed by position."""
        # GIVEN an OP the user edits and three views, one created without position
        user: User = user_token["user"]
        op = OrganismePublic(
            id="456456456",
            nom="Commune Ordre",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )
        created = {}
        for payload in (
            {"name": "A sans position"},
            {"name": "B deuxième", "position": 1},
            {"name": "C première", "position": 0, "isHidden": True},
        ):
            response = await authenticated_async_client.post(
                build_api_url("/user-view-filters"),
                json={"opId": op.id, "filters": {}, **payload},
            )
            assert response.status_code == 201
            created[payload["name"]] = response.json()

        # THEN a view created without the fields is visible and unordered
        assert created["A sans position"]["isHidden"] is False
        assert created["A sans position"]["position"] is None
        assert created["C première"]["isHidden"] is True

        # WHEN the list is read
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters?opId={op.id}")
        )

        # THEN ordered views come first by position, the unordered one last
        assert response.status_code == 200
        assert [f["name"] for f in response.json()] == [
            "C première",
            "B deuxième",
            "A sans position",
        ]

        # WHEN the first view is moved to the top and hidden
        view_id = created["A sans position"]["id"]
        response = await authenticated_async_client.patch(
            build_api_url(f"/user-view-filters/{view_id}"),
            json={"position": 0, "isHidden": True},
        )

        # THEN both fields are saved, the other fields are untouched
        assert response.status_code == 200
        data = response.json()
        assert data["position"] == 0
        assert data["isHidden"] is True
        assert data["name"] == "A sans position"

        # WHEN a negative position is sent
        response = await authenticated_async_client.patch(
            build_api_url(f"/user-view-filters/{view_id}"),
            json={"position": -1},
        )

        # THEN it is rejected
        assert response.status_code == 422

        # WHEN isHidden is sent as null
        response = await authenticated_async_client.patch(
            build_api_url(f"/user-view-filters/{view_id}"),
            json={"isHidden": None},
        )

        # THEN it is rejected on the field and the view keeps its value
        assert response.status_code == 422
        error = response.json()["detail"][0]
        assert error["type"] == "value_error.none_forbidden"
        assert error["loc"] == ["body", "isHidden"]
        response = await authenticated_async_client.get(
            build_api_url(f"/user-view-filters/{view_id}")
        )
        assert response.json()["isHidden"] is True
