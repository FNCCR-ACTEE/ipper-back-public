from datetime import date

from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerList:
    async def test_get_single_pdl_by_id(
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

        expected_result = {
            "id": str(pdl_hierarchy["pdl"].id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901234",
            "unit": "kwh",
            "customIdentifier": "PDL_00007",
            "position": {"type": "Point", "coordinates": [2.4255611, 48.8481729]},
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Enedis",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "tarif": "C1",
                "puissanceSouscrite": 9,
            },
            "marqueModele": "Linky",
            "dateMiseEnService": "2025-01-02",
            "estCommunicant": False,
            "descriptionEquipements": None,
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "siteName": "Test Site 001",
                        "percentage": None,
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "batimentName": "Test Batiment 002",
                                "percentage": 55,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "batimentName": "Test Batiment 001",
                                "percentage": 45,
                            },
                        ],
                    },
                ],
            },
            "lastDataUpdate": None,
            "mandatStatus": "pending",
            "distributeur": None,
            "distributeurVerifieAt": None,
            "estOrphelin": False,
            "typeRattachement": "sites_batiments",
            "armoire": None,
        }

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
        )
        assert response.status_code == 200
        assert response.json() == expected_result

    async def test_get_single_pdl_by_id_access_denied(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """Test getting a PDL without permission returns 404."""
        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
        )
        assert response.status_code == 404

    async def test_get_pdl_for_site(
        self,
        pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        # noise: another site under the same OP, plus a PDL on it without
        # any distribution row → it should not appear when filtering by site.
        await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 001",
        )
        _ = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678909999",
            op=pdl_hierarchy["op"],
            type_energie="electricite",
            custom_identifier="PDL_00007",
            mandat_status=MandateStatusEnum.pending,
        )

        expected_result = {
            "items": [
                {
                    "id": str(pdl_hierarchy["pdl"].id),
                    "opId": str(pdl_hierarchy["op"].id),
                    "typeEnergie": "electricite",
                    "pdlIdentifier": "12345678901234",
                    "unit": "kwh",
                    "customIdentifier": "PDL_00007",
                    "position": {
                        "type": "Point",
                        "coordinates": [2.4255611, 48.8481729],
                    },
                    "description": "PDL Description",
                    "contrat": {
                        "identifiant": "0000111",
                        "fournisseur": "Enedis",
                        "dateDebut": "2025-01-01",
                        "dateFin": "2025-12-31",
                        "tarif": "C1",
                        "puissanceSouscrite": 9,
                    },
                    "marqueModele": "Linky",
                    "dateMiseEnService": "2025-01-02",
                    "estCommunicant": False,
                    "descriptionEquipements": None,
                    "distribution": {
                        "items": [
                            {
                                "siteId": str(pdl_hierarchy["site"].id),
                                "siteName": "Test Site 001",
                                "percentage": None,
                                "batiments": [
                                    {
                                        "batimentId": str(pdl_hierarchy["bat2"].id),
                                        "batimentName": "Test Batiment 002",
                                        "percentage": 55,
                                    },
                                    {
                                        "batimentId": str(pdl_hierarchy["bat1"].id),
                                        "batimentName": "Test Batiment 001",
                                        "percentage": 45,
                                    },
                                ],
                            },
                        ],
                    },
                    "lastDataUpdate": None,
                    "mandatStatus": "pending",
                    "distributeur": None,
                    "distributeurVerifieAt": None,
                    "estOrphelin": False,
                    "typeRattachement": "sites_batiments",
                    "armoire": None,
                }
            ],
            "total": 1,
        }

        response = await authenticated_async_client.get(
            build_api_url(f"pdls?siteId={pdl_hierarchy['site'].id!s}"),
        )
        assert response.status_code == 200
        assert response.json() == expected_result

    async def test_get_pdl_for_op(
        self,
        pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        other_op = await OrganismePublicFactory.create(session=integration_db_session)
        await SiteFactory.create(
            session=integration_db_session, op_id=other_op.id, nom="Test Site 001"
        )
        _ = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678909999",
            op=other_op,
            type_energie="electricite",
            custom_identifier="PDL_00007",
            mandat_status=MandateStatusEnum.pending,
        )

        expected_result = {
            "items": [
                {
                    "id": str(pdl_hierarchy["pdl"].id),
                    "opId": str(pdl_hierarchy["op"].id),
                    "typeEnergie": "electricite",
                    "pdlIdentifier": "12345678901234",
                    "unit": "kwh",
                    "customIdentifier": "PDL_00007",
                    "position": {
                        "type": "Point",
                        "coordinates": [2.4255611, 48.8481729],
                    },
                    "description": "PDL Description",
                    "contrat": {
                        "identifiant": "0000111",
                        "fournisseur": "Enedis",
                        "dateDebut": "2025-01-01",
                        "dateFin": "2025-12-31",
                        "tarif": "C1",
                        "puissanceSouscrite": 9,
                    },
                    "marqueModele": "Linky",
                    "dateMiseEnService": "2025-01-02",
                    "estCommunicant": False,
                    "descriptionEquipements": None,
                    "distribution": {
                        "items": [
                            {
                                "siteId": str(pdl_hierarchy["site"].id),
                                "siteName": "Test Site 001",
                                "percentage": None,
                                "batiments": [
                                    {
                                        "batimentId": str(pdl_hierarchy["bat2"].id),
                                        "batimentName": "Test Batiment 002",
                                        "percentage": 55,
                                    },
                                    {
                                        "batimentId": str(pdl_hierarchy["bat1"].id),
                                        "batimentName": "Test Batiment 001",
                                        "percentage": 45,
                                    },
                                ],
                            },
                        ],
                    },
                    "lastDataUpdate": None,
                    "mandatStatus": "pending",
                    "distributeur": None,
                    "distributeurVerifieAt": None,
                    "estOrphelin": False,
                    "typeRattachement": "sites_batiments",
                    "armoire": None,
                }
            ],
            "total": 1,
        }

        response = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={pdl_hierarchy['op'].id!s}"),
        )
        assert response.status_code == 200
        assert response.json() == expected_result

    async def test_get_pdl_without_site(
        self, integration_db_session, authenticated_async_client, new_user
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
            custom_identifier="PDL_00007",
            mandat_status=MandateStatusEnum.pending,
        )

        expected_result = {
            "items": [
                {
                    "id": str(pdl.id),
                    "opId": str(op.id),
                    "typeEnergie": "electricite",
                    "pdlIdentifier": "12345678901234",
                    "unit": "kwh",
                    "customIdentifier": "PDL_00007",
                    "position": {
                        "type": "Point",
                        "coordinates": [2.4255611, 48.8481729],
                    },
                    "description": "PDL Description",
                    "contrat": {
                        "identifiant": "0000111",
                        "fournisseur": "Enedis",
                        "dateDebut": "2025-01-01",
                        "dateFin": "2025-12-31",
                        "tarif": "C1",
                        "puissanceSouscrite": 9,
                    },
                    "marqueModele": "Linky",
                    "dateMiseEnService": "2025-01-02",
                    "estCommunicant": False,
                    "descriptionEquipements": None,
                    "distribution": {"items": []},
                    "lastDataUpdate": None,
                    "mandatStatus": "pending",
                    "distributeur": None,
                    "distributeurVerifieAt": None,
                    "estOrphelin": True,
                    "typeRattachement": "sites_batiments",
                    "armoire": None,
                }
            ],
            "total": 1,
        }

        response = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={op.id!s}"),
        )
        assert response.status_code == 200
        assert response.json() == expected_result

    async def test_last_data_update_network_uses_latest_consommation(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a network PDL with consommations spanning two years
        WHEN getting the PDL
        THEN lastDataUpdate is the first day of the latest (annee, mois) period.

        December 2025 and January 2026 are both present: the tuple-max is
        January 2026, which a naive max(mois) would miss (it would pick month 12).
        """
        # GIVEN
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl_hierarchy["pdl"],
            annee=2025,
            mois=12,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl_hierarchy["pdl"],
            annee=2026,
            mois=1,
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
        )

        # THEN
        assert response.status_code == 200
        assert response.json()["lastDataUpdate"] == "2026-01-01T00:00:00Z"

    async def test_last_data_update_off_network_uses_latest_livraison(
        self,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an off-network PDL with two livraisons
        WHEN getting the PDL
        THEN lastDataUpdate is the exact day of the latest delivery.
        """
        # GIVEN
        op = await OrganismePublicFactory.create(session=integration_db_session)
        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=op,
            type_energie=EnergyTypeEnum.fioul_domestique.value,
            unit="litre",
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            date_livraison=date(2026, 3, 10),
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            date_livraison=date(2026, 5, 17),
        )

        # WHEN
        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl.id}"),
        )

        # THEN
        assert response.status_code == 200
        assert response.json()["lastDataUpdate"] == "2026-05-17T00:00:00Z"

    async def test_pdl_becomes_orphan_when_its_last_site_is_deleted(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a PDL split between the two batiments of a single site, with
        a consumption
        WHEN that site is deleted (PDL kept)
        THEN the PDL is listed as orphan with an empty distribution and its
        consumption is untouched (IS-2019)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.admin,
        )
        pdl = pdl_hierarchy["pdl"]
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=3
        )

        before = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={pdl_hierarchy['op'].id}")
        )
        assert before.status_code == 200
        assert before.json()["items"][0]["estOrphelin"] is False

        delete_response = await authenticated_async_client.delete(
            build_api_url(f"sites/{pdl_hierarchy['site'].id}")
        )
        assert delete_response.status_code in (200, 204), delete_response.content
        # The integration session is shared by every request: drop the PDL
        # distribution loaded by the first GET so the next one reflects the
        # cascade (a real request starts from a fresh session).
        integration_db_session.expire(pdl, ["distribution"])

        after = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={pdl_hierarchy['op'].id}")
        )
        assert after.status_code == 200
        items = after.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == str(pdl.id)
        assert items[0]["estOrphelin"] is True
        assert items[0]["distribution"] == {"items": []}
        # The consumption history is kept on the orphan PDL
        assert items[0]["lastDataUpdate"] == "2025-03-01T00:00:00Z"

        detail = await authenticated_async_client.get(build_api_url(f"pdls/{pdl.id}"))
        assert detail.status_code == 200
        assert detail.json()["estOrphelin"] is True

    async def test_pdl_in_sites_mode_is_not_orphan(
        self, integration_db_session, authenticated_async_client, new_user
    ):
        """GIVEN a PDL attached to a site in sites mode (no batiment split)
        WHEN the PDLs of the OP are listed
        THEN the PDL is not flagged as orphan (IS-2019)
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.reader,
        )
        site = await SiteFactory.create(session=integration_db_session, op_id=op.id)
        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901234",
            op=op,
            type_energie="electricite",
            mandat_status=MandateStatusEnum.pending,
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls?opId={op.id}")
        )
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["estOrphelin"] is False
        assert items[0]["distribution"]["items"][0]["siteId"] == str(site.id)
