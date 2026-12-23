from app.enums.role import RoleEnum

from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerCheckIdentifier:
    async def test_check_identifier_returns_not_unique_when_pdl_already_in_db(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A PDL identifier already in DB for this OP is reported as not unique."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "12345678901234",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "valid": False,
            "checks": {
                "formatValid": True,
                "unique": False,
            },
        }

    async def test_check_identifier_returns_valid_when_pdl_unknown_in_db(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "99999999999999",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "valid": True,
            "checks": {
                "formatValid": True,
                "unique": True,
            },
        }

    async def test_check_identifier_accepts_alphanumeric_with_hyphen(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Local distributor identifiers (alphanumeric + hyphen) are valid."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "ABC-123-XY",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "valid": True,
            "checks": {
                "formatValid": True,
                "unique": True,
            },
        }

    async def test_check_identifier_rejects_all_hyphen_identifier(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Identifiers made only of hyphens have no alphanumeric character."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "---------",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        assert response.json() == {
            "valid": False,
            "checks": {
                "formatValid": False,
                "unique": True,
            },
        }

    async def test_check_identifier_missing_params(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "12345678901234",
            },
        )
        assert response.status_code == 422

    async def test_check_identifier_invalid_format_electricite(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "abc",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is False
        assert body["checks"] == {
            "formatValid": False,
            "unique": True,
        }

    async def test_check_identifier_invalid_format_gaz_naturel(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "123",
                "typeEnergie": "gaz_naturel",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is False
        assert body["checks"]["formatValid"] is False
