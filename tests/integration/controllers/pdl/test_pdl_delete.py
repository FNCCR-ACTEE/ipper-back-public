import uuid

from sqlalchemy import func, select

from app.enums.role import RoleEnum
from app.models.consommation_pdl import ConsommationPDL
from app.models.pdl import DistributionPDL

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerDelete:
    async def test_delete_pdl(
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

        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
        )
        assert response.status_code == 204
        assert response.content == b""

        # Verify that listing the PDLs now returns nothing
        response = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={pdl_hierarchy['op'].id!s}"),
        )
        assert response.status_code == 200
        assert response.json() == {"total": 0, "items": []}

    async def test_delete_pdl_with_motif_cascades_data(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Deletion dissociates all sites and cascades consumption data."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl_id = pdl_hierarchy["pdl"].id
        for mois in (1, 2):
            _ = await ConsommationPDLFactory.create(
                session=integration_db_session,
                pdl=pdl_hierarchy["pdl"],
                annee=2025,
                mois=mois,
            )

        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl_id}?motif=creation_erreur"),
        )
        assert response.status_code == 204

        for model in (DistributionPDL, ConsommationPDL):
            count = await integration_db_session.scalar(
                select(func.count()).select_from(model).where(model.pdl_id == pdl_id)
            )
            assert count == 0

    async def test_delete_pdl_invalid_motif(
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

        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}?motif=batiment_vendu"),
        )
        assert response.status_code == 422

    async def test_delete_pdl_access_denied(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """Test deleting a PDL without permission returns 404."""
        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
        )
        assert response.status_code == 404

    async def test_delete_non_existing_pdl(self, authenticated_async_client):
        an_id = str(uuid.uuid4())

        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{an_id}"),
        )
        assert response.status_code == 404
        assert response.json() == {
            "message": f"Aucun PDL trouvé avec l'id {an_id}",
            "name": "PDLNotFoundError",
            "status_code": 404,
        }
