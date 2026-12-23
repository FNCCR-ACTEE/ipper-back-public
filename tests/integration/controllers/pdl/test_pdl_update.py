from sqlalchemy import select

from app.enums.mandate_status import MandateStatusEnum
from app.enums.role import RoleEnum
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import PDL, DistributionPDL

from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.pdl import (
    PDLElectriciteFactory,
    PDLGazNaturelFactory,
    PDLOffNetworkFactory,
    PDLRCURFUFactory,
)
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerUpdate:
    async def test_update_pdl_electricite_full(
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

        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="electricite",
            custom_identifier="PDL_00000",
            position="POINT (0 0)",
            description="Pas de description",
            identifiant_contrat="000000000",
            fournisseur="Aucun",
            date_debut_contrat="1999-01-01",
            date_fin_contrat="1999-12-31",
            unit="kwh",
            marque_modele="Aucun",
            date_mise_en_service="1999-01-02",
            puissance_souscrite=1,
            tarif="C2",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "electricite",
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
            "descriptionEquipements": "Nouveau compteur",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 55,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 45,
                            },
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200

        expected_result = {
            "id": str(pdl.id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901236",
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
            "descriptionEquipements": "Nouveau compteur",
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
        assert response.json() == expected_result

    async def test_update_pdl_electricite_access_denied(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
    ):
        """Test updating a PDL without permission returns 404."""
        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="electricite",
            custom_identifier="PDL_00000",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "electricite",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 404

    async def test_update_pdl_gaznaturel_full(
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

        pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="gaz_naturel",
            custom_identifier="PDL_00000",
            position="POINT (0 0)",
            description="Pas de description",
            identifiant_contrat="000000000",
            fournisseur="Aucun",
            date_debut_contrat="1999-01-01",
            date_fin_contrat="1999-12-31",
            unit="kwh",
            marque_modele="Aucun",
            date_mise_en_service="1999-01-02",
            consommation_annuelle_reference=5000,
            profil_consommation="P011",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "gaz_naturel",
            "customIdentifier": "PDL_00007",
            "position": {
                "type": "Point",
                "coordinates": [2.4255611, 48.8481729],
            },
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Engie",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "consommationAnnuelleReference": 9000,
                "profilConsommation": "P017",
            },
            "marqueModele": "Autre",
            "dateMiseEnService": "2025-01-02",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 55,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 45,
                            },
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200

        expected_result = {
            "id": str(pdl.id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901236",
            "unit": "kwh",
            "customIdentifier": "PDL_00007",
            "position": {"type": "Point", "coordinates": [2.4255611, 48.8481729]},
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Engie",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "consommationAnnuelleReference": 9000,
                "profilConsommation": "P017",
                "optionTarifaire": "T1",
            },
            "marqueModele": "Autre",
            "dateMiseEnService": "2025-01-02",
            "estCommunicant": False,
            "frequenceReleve": None,
            "dateMes": None,
            "matriculeCompteur": None,
            "donneesCtSyncedAt": None,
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
        assert response.json() == expected_result

    async def test_update_pdl_gaznaturel_unit(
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
        pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901237",
            op=pdl_hierarchy["op"],
            type_energie="gaz_naturel",
            unit="m3",
        )
        url = build_api_url(f"pdls/{pdl.id}")

        # A PATCH without unit no longer rewrites the unit to kwh
        response = await authenticated_async_client.patch(
            url, json={"typeEnergie": "gaz_naturel", "description": "Chaufferie"}
        )
        assert response.status_code == 200, response.content
        assert response.json()["unit"] == "m3"

        # The unit is fixed at creation: m3 cannot become kwh
        response = await authenticated_async_client.patch(
            url, json={"typeEnergie": "gaz_naturel", "unit": "kwh"}
        )
        assert response.status_code == 400, response.content
        await integration_db_session.refresh(pdl)
        assert pdl.unit == "m3"

        response = await authenticated_async_client.patch(
            url, json={"typeEnergie": "gaz_naturel", "unit": "kg"}
        )
        assert response.status_code == 422, response.content

    async def test_update_pdl_rcu_full(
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

        pdl = await PDLRCURFUFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="rcu",
            custom_identifier="PDL_00000",
            position="POINT (0 0)",
            description="Pas de description",
            identifiant_contrat="000000000",
            fournisseur="Aucun",
            date_debut_contrat="1999-01-01",
            date_fin_contrat="1999-12-31",
            unit="kwh",
            marque_modele="Aucun",
            date_mise_en_service="1999-01-02",
            puissance_souscrite=1,
            prestataire_reseau="Aucun",
            sous_station_associee="Aucune",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "rcu",
            "customIdentifier": "PDL_00007",
            "position": {
                "type": "Point",
                "coordinates": [2.4255611, 48.8481729],
            },
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "CPCU",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "puissanceSouscrite": 15,
                "prestataireReseau": "Reseau CPCU",
                "sousStationAssociee": "Paris",
            },
            "marqueModele": "Autre",
            "dateMiseEnService": "2025-01-02",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 55,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 45,
                            },
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200

        expected_result = {
            "id": str(pdl.id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901236",
            "unit": "kwh",
            "customIdentifier": "PDL_00007",
            "position": {"type": "Point", "coordinates": [2.4255611, 48.8481729]},
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "CPCU",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "puissanceSouscrite": 15,
                "prestataireReseau": "Reseau CPCU",
                "sousStationAssociee": "Paris",
            },
            "marqueModele": "Autre",
            "dateMiseEnService": "2025-01-02",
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
        assert response.json() == expected_result

    async def test_update_pdl_propane_full(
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

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            custom_identifier="PDL_00000",
            position="POINT (0 0)",
            description="Pas de description",
            identifiant_contrat="000000000",
            fournisseur="Aucun",
            date_debut_contrat="1999-01-01",
            date_fin_contrat="1999-12-31",
            unit="m3",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "propane",
            "customIdentifier": "PDL_00007",
            "unit": "m3",
            "position": {
                "type": "Point",
                "coordinates": [2.4255611, 48.8481729],
            },
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Butagaz",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
            },
            "volumeDeStockage": 5000,
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 55,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 45,
                            },
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200

        expected_result = {
            "id": str(pdl.id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "12345678901236",
            "unit": "m3",
            "customIdentifier": "PDL_00007",
            "position": {"type": "Point", "coordinates": [2.4255611, 48.8481729]},
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Butagaz",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
            },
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
            "volumeDeStockage": 5000,
            "lastDataUpdate": None,
            "mandatStatus": "pending",
            "distributeur": None,
            "distributeurVerifieAt": None,
            "estOrphelin": False,
            "typeRattachement": "sites_batiments",
            "armoire": None,
        }
        assert response.json() == expected_result

    async def test_minimal_pdl_call(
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

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            custom_identifier="PDL_00000",
            position="POINT (0 0)",
            description="Pas de description",
            identifiant_contrat="000000000",
            fournisseur="Aucun",
            date_debut_contrat="1999-01-01",
            date_fin_contrat="1999-12-31",
            unit="kg",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "propane",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content

        expected_result = {
            "id": str(pdl.id),
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "12345678901236",
            "unit": "kg",
            "customIdentifier": "PDL_00000",
            "position": {
                "coordinates": [0, 0],
                "type": "Point",
            },
            "description": "Pas de description",
            "contrat": {
                "identifiant": "000000000",
                "fournisseur": "Aucun",
                "dateDebut": "1999-01-01",
                "dateFin": "1999-12-31",
            },
            "volumeDeStockage": 1,
            "distribution": {"items": []},
            "lastDataUpdate": None,
            "mandatStatus": "pending",
            "distributeur": None,
            "distributeurVerifieAt": None,
            "estOrphelin": True,
            "typeRattachement": "sites_batiments",
            "armoire": None,
        }
        assert response.json() == expected_result

    async def test_update_off_network_pdl_identifier_success(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH an off-network PDL with a new valid pdlIdentifier updates it."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="PROPANE-001",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            unit="kg",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "propane",
            "pdlIdentifier": "PROPANE-002",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content
        assert response.json()["pdlIdentifier"] == "PROPANE-002"

    async def test_update_rcu_pdl_identifier_success(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH an RCU PDL with a new valid pdlIdentifier updates it."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLRCURFUFactory.create(
            session=integration_db_session,
            pdl_identifier="RCU-001",
            op=pdl_hierarchy["op"],
            type_energie="rcu",
            unit="kwh",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "rcu",
            "pdlIdentifier": "RCU-002",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content
        assert response.json()["pdlIdentifier"] == "RCU-002"

    async def test_update_off_network_pdl_identifier_invalid_length(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH with a pdlIdentifier longer than 20 chars returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="PROPANE-001",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            unit="kg",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "propane",
            "pdlIdentifier": "X" * 21,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 422, response.content

    async def test_update_off_network_pdl_identifier_duplicate_conflict(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH to an identifier already used by another off-network PDL of the
        same energy_class + op returns 409."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        _existing = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="PROPANE-002",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            unit="kg",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )
        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="PROPANE-001",
            op=pdl_hierarchy["op"],
            type_energie="propane",
            unit="kg",
            volume_de_stockage=1,
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "propane",
            "pdlIdentifier": "PROPANE-002",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 409, response.content
        assert response.json()["name"] == "PDLIdentifierAlreadyExistsError"

    async def test_update_pdl_identifier_ignored_for_electricite(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Editing pdlIdentifier is off-network only: a non-off-network PATCH
        leaves the identifier unchanged (the field is ignored)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLElectriciteFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="electricite",
            unit="kwh",
            mandat_status=MandateStatusEnum.pending,
        )

        payload = {
            "typeEnergie": "electricite",
            "pdlIdentifier": "98765432109876",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content
        assert response.json()["pdlIdentifier"] == "12345678901236"

    async def test_modifying_energy_type_is_forbidden(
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

        payload = {
            "typeEnergie": "propane",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
            json=payload,
        )
        assert response.status_code == 400, response.content
        assert response.json() == {
            "message": "Le typeEnergie propane ne correspond pas à celui du PDL (electricite)",
            "name": "PDLEnergyTypeMismatchError",
            "status_code": 400,
        }

    async def test_modifying_unit_is_forbidden(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The unit is fixed at creation: a different unit is refused, even on a
        PDL without any delivery."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="pellets",
            description="Pas de description",
            unit="kg",
        )
        pdl_id = pdl.id

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_id}"),
            json={
                "typeEnergie": "pellets",
                "unit": "kwh",
                "description": "PDL Description",
            },
        )
        assert response.status_code == 400, response.content
        assert response.json() == {
            "message": (
                "L'unité d'un PDL ne peut pas être modifiée après sa création "
                "(unité actuelle : kg, unité demandée : kwh). "
                "Pour utiliser une autre unité, créez un nouveau PDL."
            ),
            "name": "PDLUnitNonModifiableError",
            "status_code": 400,
        }

        integration_db_session.expire_all()
        unit, description = (
            await integration_db_session.execute(
                select(PDL.unit, PDL.description).where(PDL.id == pdl_id)
            )
        ).one()
        assert unit == "kg"
        assert description == "Pas de description"

    async def test_modifying_unit_is_forbidden_with_livraisons(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A refused unit change leaves the PDL and its deliveries untouched."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="pellets",
            unit="kg",
        )
        pdl_id = pdl.id
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl_id,
            quantite_livree=50.0,
            unit="kg",
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_id}"),
            json={"typeEnergie": "pellets", "unit": "kwh"},
        )
        assert response.status_code == 400, response.content
        assert response.json()["name"] == "PDLUnitNonModifiableError"

        integration_db_session.expire_all()
        pdl_unit = await integration_db_session.scalar(
            select(PDL.unit).where(PDL.id == pdl_id)
        )
        assert pdl_unit == "kg"
        livraisons = (
            await integration_db_session.execute(
                select(LivraisonPDL.quantite_livree, LivraisonPDL.unit).where(
                    LivraisonPDL.pdl_id == pdl_id
                )
            )
        ).all()
        assert [(float(q), u) for q, u in livraisons] == [(50.0, "kg")]

    async def test_update_with_same_unit_is_accepted(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Resending the stored unit is not a modification: the other fields
        are still updated."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            pdl_identifier="12345678901236",
            op=pdl_hierarchy["op"],
            type_energie="pellets",
            description="Pas de description",
            unit="kg",
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json={
                "typeEnergie": "pellets",
                "unit": "kg",
                "description": "PDL Description",
            },
        )
        assert response.status_code == 200, response.content
        assert response.json()["unit"] == "kg"
        assert response.json()["description"] == "PDL Description"

    async def test_distribution_pdl_empty_items_resets_to_orphan(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # Switching to batiments mode with empty items detaches the PDL from
        # any site (no rows in distribution_pdl → distribution exposed as empty items).
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "typeEnergie": "electricite",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
            json=payload,
        )

        assert response.status_code == 200, response.content
        assert response.json()["distribution"] == {"items": []}

    async def test_pdl_site_distribution_update(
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

        new_site = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )

        bat3 = await BatimentFactory.create(
            session=integration_db_session,
            site=new_site,
            nom="Test Batiment 003",
        )
        bat4 = await BatimentFactory.create(
            session=integration_db_session,
            site=new_site,
            nom="Test Batiment 004",
        )

        payload = {
            "typeEnergie": "electricite",
            "distribution": {
                "items": [
                    {
                        "siteId": str(new_site.id),
                        "batiments": [
                            {"batimentId": str(bat4.id), "percentage": 60},
                            {"batimentId": str(bat3.id), "percentage": 40},
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
            json=payload,
        )

        assert response.status_code == 200, response.content
        assert response.json()["distribution"] == {
            "items": [
                {
                    "siteId": str(new_site.id),
                    "siteName": "Test Site 002",
                    "percentage": None,
                    "batiments": [
                        {
                            "batimentId": str(bat4.id),
                            "batimentName": "Test Batiment 004",
                            "percentage": 60,
                        },
                        {
                            "batimentId": str(bat3.id),
                            "batimentName": "Test Batiment 003",
                            "percentage": 40,
                        },
                    ],
                },
            ],
        }

    async def test_pdl_distribution_update_returns_unfilled_batiments(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # PATCH keeping only bat1 filled: the response must still list bat2
        # (same site, no distribution row) with percentage 0.
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "typeEnergie": "electricite",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 60,
                            },
                        ],
                    },
                ],
            },
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}"),
            json=payload,
        )

        assert response.status_code == 200, response.content
        assert response.json()["distribution"]["items"] == [
            {
                "siteId": str(pdl_hierarchy["site"].id),
                "siteName": "Test Site 001",
                "percentage": None,
                "batiments": [
                    {
                        "batimentId": str(pdl_hierarchy["bat1"].id),
                        "batimentName": "Test Batiment 001",
                        "percentage": 60,
                    },
                    {
                        "batimentId": str(pdl_hierarchy["bat2"].id),
                        "batimentName": "Test Batiment 002",
                        "percentage": 0,
                    },
                ],
            },
        ]

    async def _create_orphan_pdl(self, session, op, with_consommation=True):
        pdl = await PDLElectriciteFactory.create(
            session=session,
            pdl_identifier="12345678901299",
            op=op,
            type_energie="electricite",
            mandat_status=MandateStatusEnum.pending,
        )
        if with_consommation:
            await ConsommationPDLFactory.create(
                session=session, pdl=pdl, annee=2025, mois=2, consommation=321.0
            )
        return pdl

    async def test_attach_orphan_pdl_to_sites_with_distribution_only_body(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an orphan PDL (no distribution row) holding a consumption
        WHEN it is patched with a distribution-only body (no typeEnergie)
        splitting it 60/40 between two sites
        THEN the PDL is no longer orphan, the split matches, it is listed
        under its sites and its consumption is kept (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await self._create_orphan_pdl(integration_db_session, pdl_hierarchy["op"])
        site_a = pdl_hierarchy["site"]
        site_b = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )

        payload = {
            "distribution": {
                "items": [
                    {"siteId": str(site_a.id), "percentage": 60},
                    {"siteId": str(site_b.id), "percentage": 40},
                ],
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"), json=payload
        )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["estOrphelin"] is False
        assert {
            (item["siteId"], item["percentage"])
            for item in body["distribution"]["items"]
        } == {(str(site_a.id), 60), (str(site_b.id), 40)}
        # Consumption history survives the attachment
        assert body["lastDataUpdate"] == "2025-02-01T00:00:00Z"

        rows = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
                )
            )
            .scalars()
            .all()
        )
        assert {(r.site_id, r.batiment_id, r.percentage) for r in rows} == {
            (site_a.id, None, 60),
            (site_b.id, None, 40),
        }
        consos = (
            (
                await integration_db_session.execute(
                    select(ConsommationPDL).where(ConsommationPDL.pdl_id == pdl.id)
                )
            )
            .scalars()
            .all()
        )
        assert [c.consommation for c in consos] == [321.0]

        for site in (site_a, site_b):
            listed = await authenticated_async_client.get(
                build_api_url(f"pdls?siteId={site.id}")
            )
            assert listed.status_code == 200
            assert str(pdl.id) in {item["id"] for item in listed.json()["items"]}

    async def test_attach_orphan_pdl_to_batiments_with_one_batiment_at_0(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an orphan PDL
        WHEN it is patched in batiments mode with one batiment at 0 % and the
        other at 80 %
        THEN the attachment is accepted and the PDL is no longer orphan (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await self._create_orphan_pdl(
            integration_db_session, pdl_hierarchy["op"], with_consommation=False
        )

        payload = {
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 80,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 0,
                            },
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"), json=payload
        )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["estOrphelin"] is False
        assert body["distribution"]["items"][0]["siteId"] == str(
            pdl_hierarchy["site"].id
        )
        assert {
            (bat["batimentId"], bat["percentage"])
            for bat in body["distribution"]["items"][0]["batiments"]
        } == {(str(pdl_hierarchy["bat1"].id), 80), (str(pdl_hierarchy["bat2"].id), 0)}

    async def test_attach_orphan_pdl_rejects_site_at_0_percent(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an orphan PDL
        WHEN it is patched in sites mode with a selected site at 0 %
        THEN the request is rejected and the PDL stays orphan (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await self._create_orphan_pdl(
            integration_db_session, pdl_hierarchy["op"], with_consommation=False
        )

        payload = {
            "distribution": {
                "items": [{"siteId": str(pdl_hierarchy["site"].id), "percentage": 0}],
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"), json=payload
        )
        assert response.status_code == 422, response.content

        detail = await authenticated_async_client.get(build_api_url(f"pdls/{pdl.id}"))
        assert detail.json()["estOrphelin"] is True

    async def test_attach_orphan_pdl_rejects_site_with_all_batiments_at_0(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an orphan PDL
        WHEN it is patched in batiments mode with every batiment of the site at 0 %
        THEN the request is rejected and the PDL stays orphan (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = await self._create_orphan_pdl(
            integration_db_session, pdl_hierarchy["op"], with_consommation=False
        )

        payload = {
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 0,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "percentage": 0,
                            },
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"), json=payload
        )
        assert response.status_code == 422, response.content

        detail = await authenticated_async_client.get(build_api_url(f"pdls/{pdl.id}"))
        assert detail.json()["estOrphelin"] is True

    async def test_attach_orphan_pdl_forbidden_for_reader(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an orphan PDL and a user with the reader role on the OP
        WHEN the reader tries to attach the PDL to a site
        THEN the request is refused (existence hidden: 404) and the PDL stays
        orphan (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        pdl = await self._create_orphan_pdl(
            integration_db_session, pdl_hierarchy["op"], with_consommation=False
        )

        payload = {
            "distribution": {
                "items": [{"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}],
            },
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"), json=payload
        )
        assert response.status_code == 404, response.content

        rows = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
                )
            )
            .scalars()
            .all()
        )
        assert rows == []
