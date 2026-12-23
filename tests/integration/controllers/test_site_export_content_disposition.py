"""Integration test for the sites Excel export filename contract: the backend
supplies the download filename via the `Content-Disposition` header (readable
by the front since all calls are same-origin).
"""

from app.enums.role import RoleEnum

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


class TestSitesExportContentDisposition:
    """`/sites/export` must carry a backend-built attachment filename."""

    async def test_export_response_carries_attachment_filename(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN: A user with access to an OP that has one site
        WHEN:  GET /sites/export?opId=<id> is called
        THEN:  The `Content-Disposition` header carries an attachment
               filename built by the backend.
        """
        # GIVEN
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Export CORS"
        )
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Export CORS"
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"sites/export?opId={op.id}"),
        )

        # THEN
        assert response.status_code == 200
        content_disposition = response.headers.get("content-disposition", "")
        assert content_disposition.startswith("attachment; filename="), (
            f"Expected an attachment filename, got: {content_disposition!r}"
        )
