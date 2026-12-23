"""Integration tests for the users Excel export endpoint.

The export is reserved to the global IPPER roles (ipper_editor, ipper_admin)
through the ``read`` permission on the ``administration`` module. Roles scoped
to an organisme public — including ``admin`` — have no access to that module
and are rejected.
"""

from io import BytesIO

from openpyxl import load_workbook
import pytest

from app.constants.user_export import HEADER_EMAIL, HEADER_NOMBRE_CONNEXIONS
from app.core.constants import MEDIA_TYPE
from app.core.settings import get_cryptography_settings
from app.enums.role import RoleEnum
from app.models.user import User
from app.models.user_role import UserRole
from app.utils.jwt import create_access_token

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.utils.api import build_api_url


EXPORT_URL = build_api_url("users/export")


async def _make_user_with_role(
    integration_db_session,
    role: RoleEnum,
    op_id: str | None,
    slug: str,
) -> User:
    """Create an active user holding a single role, global when op_id is None."""
    user = await UserFactory.create(
        session=integration_db_session,
        email=f"export-{slug}@test.fr",
        is_active=True,
        is_pending=False,
    )
    integration_db_session.add(UserRole(user_id=user.id, role=role, op_id=op_id))
    await integration_db_session.commit()
    return user


async def _client_for_role(
    async_integration_client,
    integration_db_session,
    role: RoleEnum,
    slug: str,
    op_scoped: bool = False,
):
    """Authenticate the shared client as a user holding the given role."""
    op_id = None
    if op_scoped:
        op = await OrganismePublicFactory.create(session=integration_db_session)
        op_id = op.id

    user = await _make_user_with_role(integration_db_session, role, op_id, slug)
    token = create_access_token(user, get_cryptography_settings())
    async_integration_client.headers["Authorization"] = f"Bearer {token}"
    return async_integration_client


class TestUsersExportAuthorization:
    """GET /users/export — who may download the users listing."""

    async def test_ipper_editor_can_download_export(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user holding the global ipper_editor role
        WHEN requesting the users export
        THEN the Excel file is returned as an attachment
        """
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_editor,
            "editor",
        )

        response = await client.get(EXPORT_URL)

        assert response.status_code == 200
        assert response.headers["content-type"] == MEDIA_TYPE
        assert "attachment" in response.headers["content-disposition"]
        assert "export_membres" in response.headers["content-disposition"]

    async def test_ipper_admin_can_download_export(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user holding the global ipper_admin role
        WHEN requesting the users export
        THEN the Excel file is still returned (no regression)
        """
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_admin,
            "admin",
        )

        response = await client.get(EXPORT_URL)

        assert response.status_code == 200
        assert response.headers["content-type"] == MEDIA_TYPE
        assert "attachment" in response.headers["content-disposition"]

    @pytest.mark.parametrize(
        ("role", "slug"),
        [
            (RoleEnum.admin, "op-admin"),
            (RoleEnum.editor, "op-editor"),
            (RoleEnum.reader, "op-reader"),
        ],
    )
    async def test_op_scoped_roles_are_rejected(
        self, async_integration_client, integration_db_session, role, slug
    ):
        """GIVEN a user holding a role scoped to an organisme public
        WHEN requesting the users export
        THEN access is denied, the administration module being out of reach
        """
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            role,
            slug,
            op_scoped=True,
        )

        response = await client.get(EXPORT_URL)

        assert response.status_code == 403

    async def test_unauthenticated_request_is_rejected(self, async_integration_client):
        """GIVEN no authentication
        WHEN requesting the users export
        THEN the request is rejected
        """
        async_integration_client.headers.pop("Authorization", None)

        response = await async_integration_client.get(EXPORT_URL)

        assert response.status_code in (401, 403)


class TestUsersExportContent:
    """GET /users/export — what the generated workbook actually contains."""

    async def test_login_counter_column_is_exported(
        self, async_integration_client, integration_db_session
    ):
        """GIVEN a user having logged in several times
        WHEN downloading the users export
        THEN the "Nombre de connexions" column holds that user's counter
        """
        client = await _client_for_role(
            async_integration_client,
            integration_db_session,
            RoleEnum.ipper_admin,
            "counter",
        )
        counted_user = await UserFactory.create(
            session=integration_db_session,
            email="counted@test.fr",
            nom="Zzz-Counted",
            is_active=True,
            is_pending=False,
            nombre_connexions=7,
        )

        response = await client.get(EXPORT_URL)

        assert response.status_code == 200
        sheet = load_workbook(BytesIO(response.content)).active
        headers = [cell.value for cell in sheet[1]]
        assert HEADER_NOMBRE_CONNEXIONS in headers

        counter_column = headers.index(HEADER_NOMBRE_CONNEXIONS)
        email_column = headers.index(HEADER_EMAIL)
        counters = {
            row[email_column]: row[counter_column]
            for row in sheet.iter_rows(min_row=2, values_only=True)
        }
        assert counters[counted_user.email] == 7
        # The account performing the export never logged in through ProConnect
        assert counters["export-counter@test.fr"] == 0
