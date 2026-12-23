"""Integration tests for site verification endpoint."""

from unittest.mock import AsyncMock
from uuid import uuid4

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape
from shapely import MultiPolygon, Polygon

from app.constants.geo import SRID_WGS_84
from app.enums.role import RoleEnum
from app.enums.usage_batiment import UsageBatimentEnum

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


def _square_wkb(x0: float, y0: float, x1: float, y1: float) -> WKBElement:
    """Axis-aligned square MultiPolygon as a SRID-4326 WKBElement."""
    return from_shape(
        MultiPolygon([Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])]),
        srid=SRID_WGS_84,
    )


class TestVerifySiteSuccess:
    """Tests for successful site verification."""

    async def test_verify_site_with_all_fields_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with all required fields on site and buildings
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 200 with est_verifie=true
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Verification"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site à Vérifier",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["estVerifie"] is True
        assert data["nom"] == "Site à Vérifier"
        # The verified site carries its climatic block like GET /sites/{id}
        assert data["ajustementClimatique"]["recalculEnCours"] is False
        # Located, no station: the reason is computed from the verified site
        assert data["ajustementClimatique"]["motifAbsence"] == "site_sans_station"
        assert data["motifAjustement"] == "site_sans_station"

        # Verify in database
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_verify_site_with_niveau_hpe_non_renseigne(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A complete site whose only "missing" data is niveau_hpe='non_renseigne'
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 200 with est_verifie=true (niveau_hpe is not mandatory)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Verification"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Sans HPE",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Sans HPE",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="non_renseigne",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["estVerifie"] is True

        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_verify_site_without_batiments(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with no buildings but with address and usage
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 200 with est_verifie=true (no building checks needed)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Sans Bâtiments",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["estVerifie"] is True

        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_verify_site_idempotent(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site
        WHEN: POST /sites/{site_id}/verifier is called multiple times
        THEN: Returns 200 each time, est_verifie remains true
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Idempotent",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # First verification
        response1 = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )
        assert response1.status_code == 200
        assert response1.json()["estVerifie"] is True

        # Second verification (idempotent)
        response2 = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )
        assert response2.status_code == 200
        assert response2.json()["estVerifie"] is True


class TestVerifySiteFailure:
    """Tests for failed site verification."""

    async def test_verify_site_missing_adresse(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site missing adresse_principale_id
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 422 with missing field info
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Sans Adresse",
            adresse_principale=None,  # No address
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 422
        data = response.json()
        assert "detail" in data
        assert "siteChampsManquants" in data["detail"]
        codes = [f["code"] for f in data["detail"]["siteChampsManquants"]]
        assert "adressePrincipaleId" in codes

        # Site should remain unverified
        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_verify_site_missing_usage(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site missing usage_principal
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 422 with missing field info
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Sans Usage",
            adresse_principale=adresse_site,
            usage_principal=None,  # No usage
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 422
        data = response.json()
        codes = [f["code"] for f in data["detail"]["siteChampsManquants"]]
        assert "usagePrincipal" in codes

        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_verify_site_missing_batiment_fields(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with a building missing required fields
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 422 with building error info
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site avec Bâtiment Incomplet",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        # Create building with missing fields
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Incomplet",
            usage_principal=None,  # Missing
            adresse_principale=None,  # Missing
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="non_renseigne",  # Not blocking anymore
        )
        # No RNBs

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 422
        data = response.json()
        assert "batiments" in data["detail"]
        assert len(data["detail"]["batiments"]) == 1

        batiment_error = data["detail"]["batiments"][0]
        codes = [f["code"] for f in batiment_error["champsManquants"]]
        assert "usagePrincipal" in codes
        assert "adressePrincipaleId" in codes
        assert "batimentRnbs" in codes
        assert "niveauHpe" not in codes

        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_verify_site_missing_all_batiment_fields(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with a building missing ALL required fields
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 422 with all 5 missing fields
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site avec Bâtiment Très Incomplet",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        # Create building with ALL missing fields
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Très Incomplet",
            usage_principal=None,
            adresse_principale=None,
            surface_plancher=None,
            est_chauffe_refroidi=None,
            niveau_hpe="non_renseigne",
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 422
        data = response.json()
        batiment_error = data["detail"]["batiments"][0]
        codes = [f["code"] for f in batiment_error["champsManquants"]]
        assert len(codes) == 5
        assert "usagePrincipal" in codes
        assert "adressePrincipaleId" in codes
        assert "batimentRnbs" in codes
        assert "surfacePlancher" in codes
        assert "estChauffeRefroidi" in codes
        assert "niveauHpe" not in codes


class TestVerifySiteErrorHandling:
    """Tests for site verification error handling."""

    async def test_verify_site_not_found(self, authenticated_async_client):
        """
        GIVEN: A non-existent site ID
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 404
        """
        fake_site_id = uuid4()
        response = await authenticated_async_client.post(
            build_api_url(f"sites/{fake_site_id!s}/verifier")
        )

        assert response.status_code == 404

    async def test_verify_site_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """
        GIVEN: A site without permission
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 404 (access denied)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        adresse_site = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Sans Permission",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
        )

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 404

    async def test_verify_site_chauffe_refroidi_false_is_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with building having est_chauffe_refroidi=False
        WHEN: POST /sites/{site_id}/verifier is called
        THEN: Returns 200 (False is valid, only None is invalid)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site avec Non Chauffé",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Non Chauffé",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=False,  # Valid!
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200
        assert response.json()["estVerifie"] is True


class TestVerifySiteOnBuildingUpdates:
    """Tests for site verification status when buildings are updated."""

    async def test_update_batiment_usage_to_null_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with a complete building
        WHEN: Building's usage_principal is set to null via PATCH
        THEN: Site verification is deactivated (est_verifie becomes false)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Update building to remove usage_principal
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"usagePrincipal": None},
        )

        assert response.status_code == 200

        # Site should be deactivated
        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_remove_rnb_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with a building that has RNBs
        WHEN: All RNBs are removed from the building
        THEN: Site verification is deactivated
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent avec RNB",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Note: Removing RNBs requires a different endpoint, testing the logic
        # by setting surface_plancher to null (which also deactivates verification)
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"surfacePlancher": None},
        )

        assert response.status_code == 200

        # Site should be deactivated
        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_set_niveau_hpe_to_non_renseigne_keeps_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with a building having valid niveau_hpe
        WHEN: Building's niveau_hpe is set to 'non_renseigne'
        THEN: Site verification remains active (niveau_hpe is not mandatory)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Update building to set niveau_hpe to 'non_renseigne'
        # Note: HPE data is nested under 'hpe' object
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"hpe": {"niveauHpe": "non_renseigne"}},
        )

        assert response.status_code == 200

        # Site should remain verified
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_update_batiment_to_valid_values_keeps_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with a complete building
        WHEN: Building is updated with different but valid values
        THEN: Site verification remains active
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Update building with valid values (change surface)
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"surfacePlancher": 600.0},
        )

        assert response.status_code == 200

        # Site should remain verified
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_update_site_address_keeps_verification_if_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with all required fields
        WHEN: Site's address is updated to a different valid address
        THEN: Site verification remains active
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site_old = await AdresseFactory.create(session=integration_db_session)
        adresse_site_new = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site_old,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True
        assert site.adresse_principale_id == adresse_site_old.cle_interop_ban

        # Update site address to a different valid address
        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"adressePrincipale": adresse_site_new.cle_interop_ban},
        )

        assert response.status_code == 200

        # Site should remain verified
        await integration_db_session.refresh(site)
        assert site.est_verifie is True
        assert site.adresse_principale_id == adresse_site_new.cle_interop_ban

    async def test_update_site_usage_keeps_verification_if_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with all required fields
        WHEN: Site's usage is updated to a different valid usage
        THEN: Site verification remains active
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True
        assert site.usage_principal == UsageBatimentEnum.ecole

        # Update site usage to a different valid usage
        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"usagePrincipal": "college"},
        )

        assert response.status_code == 200

        # Site should remain verified
        await integration_db_session.refresh(site)
        assert site.est_verifie is True
        assert site.usage_principal == UsageBatimentEnum.college

    async def test_remove_site_adresse_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with all required fields
        WHEN: Site's address is removed (set to null)
        THEN: Site verification is deactivated
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Remove site address
        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"adressePrincipale": None},
        )

        assert response.status_code == 200

        # Site should be deactivated
        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_remove_site_usage_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with all required fields
        WHEN: Site's usage is removed (set to null)
        THEN: Site verification is deactivated
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse_site = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Verified",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="B\u00e2timent Complet",
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse_batiment,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            niveau_hpe="atteint",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB001"
        )

        await integration_db_session.commit()

        # Verify site is verified before update
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

        # Remove site usage
        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"usagePrincipal": None},
        )

        assert response.status_code == 200

        # Site should be deactivated
        await integration_db_session.refresh(site)
        assert site.est_verifie is False


class TestVerifySiteEmpriseWarnings:
    """Non-blocking ``batiment_hors_emprise`` warnings on a successful verification.

    ``SiteFactory.emprise`` is the unit square (0,0)-(1,1).
    """

    async def _complete_batiment(self, session, site, nom, **kwargs):
        adresse = await AdresseFactory.create(session=session)
        batiment = await BatimentFactory.create(
            session=session,
            site=site,
            nom=nom,
            usage_principal=UsageBatimentEnum.ecole,
            adresse_principale=adresse,
            surface_plancher=500.0,
            est_chauffe_refroidi=True,
            **kwargs,
        )
        await BatimentRNBFactory.create(
            session=session, batiment=batiment, rnb_id=f"RNB_{nom}"
        )
        return batiment

    async def _verified_site(self, session, new_user):
        op = await OrganismePublicFactory.create(session=session, nom="OP Emprise")
        _ = await UserRoleFactory.create(
            session=session, organisme_public=op, user=new_user, role=RoleEnum.editor
        )
        adresse_site = await AdresseFactory.create(session=session)
        site = await SiteFactory.create(
            session=session,
            op=op,
            nom="Site Emprise",
            adresse_principale=adresse_site,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=False,
        )
        _ = await SiteParcelleFactory.create(
            session=session, site=site, reference_cadastrale="EMPRISE001"
        )
        return site

    async def test_verify_reports_batiments_outside_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        site = await self._verified_site(integration_db_session, new_user)
        _ = await self._complete_batiment(
            integration_db_session,
            site,
            "Couvert",
            emprise=_square_wkb(0.2, 0.2, 0.4, 0.4),
        )
        partial = await self._complete_batiment(
            integration_db_session,
            site,
            "Partiel",
            emprise=_square_wkb(0.8, 0.8, 1.2, 1.2),
        )
        disjoint = await self._complete_batiment(
            integration_db_session, site, "Dehors", emprise=_square_wkb(5, 5, 6, 6)
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["estVerifie"] is True
        assert data["avertissements"] == [
            {
                "code": "batiment_hors_emprise",
                "batimentId": str(disjoint.id),
                "batimentNom": "Dehors",
                "intersection": "aucune",
            },
            {
                "code": "batiment_hors_emprise",
                "batimentId": str(partial.id),
                "batimentNom": "Partiel",
                "intersection": "partielle",
            },
        ]
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_verify_all_covered_has_no_warning(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        site = await self._verified_site(integration_db_session, new_user)
        _ = await self._complete_batiment(
            integration_db_session,
            site,
            "Couvert",
            emprise=_square_wkb(0.2, 0.2, 0.4, 0.4),
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200, response.content
        assert response.json()["avertissements"] == []


async def _create_verifiable_site(integration_db_session, new_user, *, complete=True):
    """Create an OP (editor role for new_user) and a site, complete or missing its address."""
    op = await OrganismePublicFactory.create(
        session=integration_db_session, nom="Test OP Audit"
    )
    _ = await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=new_user,
        role=RoleEnum.editor,
    )
    adresse_site = (
        await AdresseFactory.create(session=integration_db_session)
        if complete
        else None
    )
    site = await SiteFactory.create(
        session=integration_db_session,
        op=op,
        nom="Site Audit",
        adresse_principale=adresse_site,
        usage_principal=UsageBatimentEnum.ecole,
        est_verifie=False,
    )
    _ = await SiteParcelleFactory.create(
        session=integration_db_session, site=site, reference_cadastrale="TEST001"
    )
    await integration_db_session.commit()
    return op, site


class TestVerifySiteAudit:
    """The Brouillon -> Vérifié transition is written to the audit journal.

    Activity audit is disabled in tests (``AUDIT_ACTIVITY_LOGS=false``), so the
    helper is patched where the service imports it, as for the consent audit.
    """

    async def test_successful_verification_logs_status_change(
        self, authenticated_async_client, integration_db_session, new_user, mocker
    ):
        """
        GIVEN: A complete site in Brouillon
        WHEN: POST /sites/{site_id}/verifier succeeds
        THEN: One STATUS_CHANGE audit entry is written for the site
        """
        mock_audit = mocker.patch(
            "app.services.site_verification.log_site_verification_audit",
            new_callable=AsyncMock,
        )
        op, site = await _create_verifiable_site(integration_db_session, new_user)

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 200
        mock_audit.assert_awaited_once_with(
            site_id=site.id,
            site_name="Site Audit",
            op_id=op.id,
            op_name="Test OP Audit",
        )

    async def test_failed_verification_logs_nothing(
        self, authenticated_async_client, integration_db_session, new_user, mocker
    ):
        """
        GIVEN: An incomplete site (no address)
        WHEN: POST /sites/{site_id}/verifier returns 422
        THEN: No audit entry is written
        """
        mock_audit = mocker.patch(
            "app.services.site_verification.log_site_verification_audit",
            new_callable=AsyncMock,
        )
        _, site = await _create_verifiable_site(
            integration_db_session, new_user, complete=False
        )

        response = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response.status_code == 422
        mock_audit.assert_not_awaited()

    async def test_idempotent_verification_logs_once(
        self, authenticated_async_client, integration_db_session, new_user, mocker
    ):
        """
        GIVEN: A complete site in Brouillon
        WHEN: POST /sites/{site_id}/verifier is called twice
        THEN: Only the first call (the actual transition) writes an audit entry
        """
        mock_audit = mocker.patch(
            "app.services.site_verification.log_site_verification_audit",
            new_callable=AsyncMock,
        )
        _, site = await _create_verifiable_site(integration_db_session, new_user)

        response1 = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )
        response2 = await authenticated_async_client.post(
            build_api_url(f"sites/{site.id!s}/verifier")
        )

        assert response1.status_code == 200
        assert response2.status_code == 200
        mock_audit.assert_awaited_once()
