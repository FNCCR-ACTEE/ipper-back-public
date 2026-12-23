"""Integration tests for KPI endpoint."""

from app.enums.role import RoleEnum
from app.services.site import recompute_total_site_surface

from tests.factory.batiment import BatimentFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


class TestGetKPIs:
    """GET /kpis?opId=... endpoint tests."""

    async def test_get_kpis_success(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test getting KPIs with valid data."""
        # Create test data
        op = await OrganismePublicFactory.create(session=integration_db_session)
        site1 = await SiteFactory.create(session=integration_db_session, op=op)
        site2 = await SiteFactory.create(session=integration_db_session, op=op)

        # Create buildings with surface
        await BatimentFactory.create(
            session=integration_db_session, site=site1, surface_plancher=100.0
        )
        await BatimentFactory.create(
            session=integration_db_session, site=site1, surface_plancher=200.5
        )
        await BatimentFactory.create(
            session=integration_db_session, site=site2, surface_plancher=50.0
        )

        # KPI now sums the denormalized site.surface_totale, so recompute it.
        await recompute_total_site_surface(integration_db_session, site1.id)
        await recompute_total_site_surface(integration_db_session, site2.id)
        await integration_db_session.commit()

        # Create PDLs (site association no longer required for KPI counts)
        _ = site1, site2
        await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await PDLElectriciteFactory.create(session=integration_db_session, op=op)

        # Grant user read permission
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        # Test endpoint
        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["surfacePlancherTotale"] == 350.5
        assert data["nombreSites"] == 2
        assert data["nombrePdl"] == 2
        assert data["hasBatimentsSansSurface"] is False

    async def test_get_kpis_granted_by_inherited_role(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a user whose role on the OP is inherited (is_inherited=True)
        WHEN GET /kpis?opId=... on that OP
        THEN access is granted: authorization must consider inherited roles,
             not only direct ones.
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.admin,
            is_inherited=True,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200, response.text

    async def test_get_kpis_skips_null_surfaces(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test that buildings with NULL surface_plancher are skipped in sum."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        # Building with surface
        await BatimentFactory.create(
            session=integration_db_session, site=site, surface_plancher=100.0
        )
        # Building with NULL surface (should be skipped)
        await BatimentFactory.create(
            session=integration_db_session, site=site, surface_plancher=None
        )

        # KPI sums site.surface_totale, so recompute it.
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        # Only the building with surface=100.0 is counted
        assert data["surfacePlancherTotale"] == 100.0
        assert data["hasBatimentsSansSurface"] is True

    async def test_get_kpis_empty_op(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test KPIs for OP with no data returns zeros."""
        op = await OrganismePublicFactory.create(session=integration_db_session)

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["surfacePlancherTotale"] == 0.0
        assert data["nombreSites"] == 0
        assert data["nombrePdl"] == 0
        assert data["hasBatimentsSansSurface"] is False

    async def test_get_kpis_all_null_surfaces(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test KPIs when all buildings have NULL surface."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        await BatimentFactory.create(
            session=integration_db_session, site=site, surface_plancher=None
        )
        await BatimentFactory.create(
            session=integration_db_session, site=site, surface_plancher=None
        )

        # KPI sums site.surface_totale: all-NULL surfaces → NULL (ignored by SUM).
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["surfacePlancherTotale"] == 0.0
        assert data["nombreSites"] == 1
        assert data["hasBatimentsSansSurface"] is True

    async def test_get_kpis_includes_site_fallback_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Site-level fallback surfaces must be counted in the KPI total."""
        op = await OrganismePublicFactory.create(session=integration_db_session)

        # Site with no batiment surfaces but a site-level fallback
        site_fallback = await SiteFactory.create(
            session=integration_db_session, op=op, surface_plancher=4000.0
        )
        # Site with a known batiment surface (no fallback)
        site_batiment = await SiteFactory.create(session=integration_db_session, op=op)
        await BatimentFactory.create(
            session=integration_db_session,
            site=site_batiment,
            surface_plancher=100.0,
        )

        # KPI sums site.surface_totale, so recompute it.
        await recompute_total_site_surface(integration_db_session, site_fallback.id)
        await recompute_total_site_surface(integration_db_session, site_batiment.id)
        await integration_db_session.commit()

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        # 4000 (fallback) + 100 (batiment surface) = 4100
        assert data["surfacePlancherTotale"] == 4100.0
        assert data["nombreSites"] == 2
        # No batiment without a surface: fallback site has no batiments,
        # the other site's batiment has a surface.
        assert data["hasBatimentsSansSurface"] is False

    async def test_get_kpis_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test 422 when user has no permission on OP."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        # No UserRole created for this user

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        # authorize() returns 422 for query params (body/query → 422)
        assert response.status_code == 422

    async def test_get_kpis_op_not_found(self, authenticated_async_client):
        """Test 422 when OP doesn't exist."""
        response = await authenticated_async_client.get(
            build_api_url("kpis?opId=999999999")
        )

        # authorize() returns 422 for query params (body/query → 422)
        assert response.status_code == 422

    async def test_get_kpis_missing_op_id(self, authenticated_async_client):
        """Test 422 when opId query param is missing."""
        response = await authenticated_async_client.get(build_api_url("kpis"))

        assert response.status_code == 422

    async def test_get_kpis_counts_the_water_meters_apart(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an OP holding two energy PDLs and one water meter
        WHEN GET /kpis
        THEN the water meter is counted in nombrePdl and in nombrePdlEau
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        for identifier in ("12345678901234", "12345678901235"):
            await PDLElectriciteFactory.create(
                session=integration_db_session, op=op, pdl_identifier=identifier
            )
        await PDLEauFactory.create(
            session=integration_db_session, op=op, pdl_identifier="CPT-EAU-0001"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["nombrePdl"] == 3
        assert data["nombrePdlEau"] == 1

    async def test_get_kpis_without_water_meter(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an OP holding energy PDLs only
        WHEN GET /kpis
        THEN no water meter is counted
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        await PDLElectriciteFactory.create(session=integration_db_session, op=op)

        response = await authenticated_async_client.get(
            build_api_url(f"kpis?opId={op.id}")
        )

        assert response.status_code == 200
        assert response.json()["nombrePdlEau"] == 0
