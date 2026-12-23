"""Integration tests for user-OP favorite endpoints."""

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


class TestUserOpFavoriteIntegration:
    """Integration tests for user-OP favorite feature."""

    @pytest.mark.asyncio
    async def test_get_user_favorites_empty(
        self,
        authenticated_async_client: AsyncClient,
        user_token: dict,
    ):
        """
        GIVEN an authenticated user with no favorites
        WHEN requesting their favorites list
        THEN should return empty list with 200 status
        """
        response = await authenticated_async_client.get(
            build_api_url("user-favorites/mine")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["userId"] == str(user_token["user"].id)
        assert data["total"] == 0
        assert data["favorites"] == []

    @pytest.mark.asyncio
    async def test_update_favorites_batch_add_all(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an authenticated user with no favorites
        WHEN sending PUT request with list of OPs
        THEN should add all favorites and return counts
        """
        user: User = user_token["user"]

        # Create multiple OPs
        op1 = OrganismePublic(
            id="111111111",
            nom="Commune de Test 1",
            type_op=TypeOpEnum.commune,
        )
        op2 = OrganismePublic(
            id="222222222",
            nom="Commune de Test 2",
            type_op=TypeOpEnum.commune,
        )
        op3 = OrganismePublic(
            id="333333333",
            nom="Commune de Test 3",
            type_op=TypeOpEnum.commune,
        )

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op1,
            user=user,
            role=RoleEnum.editor,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op2,
            user=user,
            role=RoleEnum.editor,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op3,
            user=user,
            role=RoleEnum.editor,
        )

        await async_insert_and_commit(integration_db_session, op1)
        await async_insert_and_commit(integration_db_session, op2)
        await async_insert_and_commit(integration_db_session, op3)

        # Add all as favorites
        batch_payload = {
            "op_ids": [str(op1.id), str(op2.id), str(op3.id)],
        }

        response = await authenticated_async_client.put(
            build_api_url("user-favorites/mine"),
            json=batch_payload,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["addedCount"] == 3
        assert data["deletedCount"] == 0

        # Verify they're added
        response = await authenticated_async_client.get(
            build_api_url("user-favorites/mine")
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 3
        favorite_ids = {fav["id"] for fav in data["favorites"]}
        assert str(op1.id) in favorite_ids
        assert str(op2.id) in favorite_ids
        assert str(op3.id) in favorite_ids

    @pytest.mark.asyncio
    async def test_update_favorites_batch_remove_some(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an authenticated user with 3 favorites
        WHEN sending PUT request with only 2 OPs
        THEN should remove 1 and keep 2
        """
        user: User = user_token["user"]

        # Create multiple OPs
        op1 = OrganismePublic(
            id="444444444",
            nom="Commune Update 1",
            type_op=TypeOpEnum.commune,
        )
        op2 = OrganismePublic(
            id="555555555",
            nom="Commune Update 2",
            type_op=TypeOpEnum.commune,
        )
        op3 = OrganismePublic(
            id="666666666",
            nom="Commune Update 3",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op1)
        await async_insert_and_commit(integration_db_session, op2)
        await async_insert_and_commit(integration_db_session, op3)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op1,
            user=user,
            role=RoleEnum.editor,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op2,
            user=user,
            role=RoleEnum.editor,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op3,
            user=user,
            role=RoleEnum.editor,
        )

        # Add all as favorites
        batch_add_payload = {
            "op_ids": [str(op1.id), str(op2.id), str(op3.id)],
        }
        response = await authenticated_async_client.put(
            build_api_url("user-favorites/mine"),
            json=batch_add_payload,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["addedCount"] == 3

        # Update favorites to remove op2
        update_payload = {
            "op_ids": [str(op1.id), str(op3.id)],
        }
        response = await authenticated_async_client.put(
            build_api_url("user-favorites/mine"),
            json=update_payload,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["addedCount"] == 0  # No new added
        assert data["deletedCount"] == 1  # One removed

        # Verify current favorites
        response = await authenticated_async_client.get(
            build_api_url("user-favorites/mine")
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        favorite_ids = {fav["id"] for fav in data["favorites"]}
        assert str(op1.id) in favorite_ids
        assert str(op2.id) not in favorite_ids
        assert str(op3.id) in favorite_ids

    @pytest.mark.asyncio
    async def test_update_favorites_batch_remove_all(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an authenticated user with favorites
        WHEN sending PUT request with empty list
        THEN should remove all favorites
        """
        user: User = user_token["user"]

        # Create OP
        op = OrganismePublic(
            id="777777777",
            nom="Commune Remove All",
            type_op=TypeOpEnum.commune,
        )
        await async_insert_and_commit(integration_db_session, op)

        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )

        # Add as favorite
        response = await authenticated_async_client.put(
            build_api_url("user-favorites/mine"),
            json={"op_ids": [str(op.id)]},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["addedCount"] == 1

        # Remove all favorites with empty list
        response = await authenticated_async_client.put(
            build_api_url("user-favorites/mine"),
            json={"op_ids": []},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["addedCount"] == 0
        assert data["deletedCount"] == 1

        # Verify all favorites removed
        response = await authenticated_async_client.get(
            build_api_url("user-favorites/mine")
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 0
        assert data["favorites"] == []
