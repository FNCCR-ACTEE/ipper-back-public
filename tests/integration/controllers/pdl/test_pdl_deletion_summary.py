import uuid

from app.enums.role import RoleEnum

from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerDeletionSummary:
    async def test_deletion_summary_multi_sites(
        self,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(
            session=integration_db_session, op_id=op.id, nom="Site A"
        )
        site_b = await SiteFactory.create(
            session=integration_db_session, op_id=op.id, nom="Site B"
        )
        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901234",
            op=op,
            type_energie="electricite",
        )
        for site in (site_a, site_b):
            _ = await DistributionPDLSitesFactory.create(
                session=integration_db_session, pdl=pdl, site=site, percentage=50
            )
        for mois in (1, 2, 3):
            _ = await ConsommationPDLFactory.create(
                session=integration_db_session, pdl=pdl, annee=2025, mois=mois
            )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl.id}/deletion-summary"),
        )

        assert response.status_code == 200
        assert response.json() == {
            "pdlId": str(pdl.id),
            "pdlIdentifier": "12345678901234",
            "sites": [
                {"id": str(site_a.id), "nom": "Site A"},
                {"id": str(site_b.id), "nom": "Site B"},
            ],
            "consommationsCount": 3,
            "livraisonsCount": 0,
            "consommationsEauCount": 0,
        }

    async def test_deletion_summary_mono_site_dedupes_batiment_rows(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A PDL distributed over 2 batiments of one site lists the site once."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}/deletion-summary"),
        )

        assert response.status_code == 200
        body = response.json()
        assert body["sites"] == [
            {"id": str(pdl_hierarchy["site"].id), "nom": "Test Site 001"}
        ]
        assert body["consommationsCount"] == 0
        assert body["livraisonsCount"] == 0

    async def test_deletion_summary_without_site_nor_data(
        self,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901234",
            op=op,
            type_energie="electricite",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl.id}/deletion-summary"),
        )

        assert response.status_code == 200
        assert response.json() == {
            "pdlId": str(pdl.id),
            "pdlIdentifier": "12345678901234",
            "sites": [],
            "consommationsCount": 0,
            "livraisonsCount": 0,
            "consommationsEauCount": 0,
        }

    async def test_deletion_summary_counts_the_years_of_a_water_meter(
        self,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A water meter recaps its annual volumes as deleted water rows."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await PDLEauFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="CPT-EAU-0001",
        )
        for annee in (2024, 2025):
            _ = await ConsommationEauFactory.create(
                session=integration_db_session, pdl=pdl, annee=annee
            )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl.id}/deletion-summary"),
        )

        assert response.status_code == 200
        body = response.json()
        assert body["consommationsEauCount"] == 2
        assert body["consommationsCount"] == 0
        assert body["livraisonsCount"] == 0

    async def test_deletion_summary_access_denied(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """Without delete permission on the OP the summary returns 404."""
        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}/deletion-summary"),
        )
        assert response.status_code == 404

    async def test_deletion_summary_non_existing_pdl(self, authenticated_async_client):
        an_id = str(uuid.uuid4())

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{an_id}/deletion-summary"),
        )
        assert response.status_code == 404
