import uuid

from sqlalchemy import select

from app.enums.role import RoleEnum
from app.models.pdl import PDL, DistributionPDL

from tests.factory.batiment import BatimentFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestPDLControllerCreate:
    async def test_create_pdl_electricite_full(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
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
            "descriptionEquipements": "Compteur Linky nouvelle génération",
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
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
            "descriptionEquipements": "Compteur Linky nouvelle génération",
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

    async def test_create_pdl_electricite_minimal(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
            "unit": "kwh",
            "customIdentifier": None,
            "position": None,
            "description": None,
            "contrat": {
                "identifiant": None,
                "fournisseur": None,
                "dateDebut": None,
                "dateFin": None,
                "tarif": None,
                "puissanceSouscrite": None,
            },
            "marqueModele": None,
            "dateMiseEnService": None,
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
        assert response.json() == expected_result

    async def test_create_pdl_stores_source_utilisateur(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """
        GIVEN: An editor on the OP
        WHEN: A PDL is created through the API
        THEN: The persisted row carries source 'utilisateur' (creation origin;
              only data-created Operat placeholders carry 'operat')
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json={
                "opId": str(pdl_hierarchy["op"].id),
                "typeEnergie": "electricite",
                "pdlIdentifier": "12345678901236",
                "distribution": {"items": []},
            },
        )
        assert response.status_code == 201

        row = (
            await integration_db_session.execute(
                select(PDL).where(PDL.id == uuid.UUID(response.json()["id"]))
            )
        ).scalar_one()
        assert row.source == "utilisateur"

    async def test_create_pdl_gaznaturel_full(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901235",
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901235",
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
                "optionTarifaire": None,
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

    async def test_create_pdl_gaznaturel_minimal(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901235",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901235",
            "unit": "kwh",
            "customIdentifier": None,
            "position": None,
            "description": None,
            "contrat": {
                "identifiant": None,
                "fournisseur": None,
                "dateDebut": None,
                "dateFin": None,
                "consommationAnnuelleReference": None,
                "profilConsommation": None,
                "optionTarifaire": None,
            },
            "marqueModele": None,
            "dateMiseEnService": None,
            "estCommunicant": False,
            "frequenceReleve": None,
            "dateMes": None,
            "matriculeCompteur": None,
            "donneesCtSyncedAt": None,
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

    async def test_create_pdl_rcu_full(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901235",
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901235",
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

    async def test_create_pdl_rcu_minimal(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901235",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901235",
            "unit": "kwh",
            "customIdentifier": None,
            "position": None,
            "description": None,
            "contrat": {
                "identifiant": None,
                "fournisseur": None,
                "dateDebut": None,
                "dateFin": None,
                "puissanceSouscrite": None,
                "prestataireReseau": None,
                "sousStationAssociee": None,
            },
            "marqueModele": None,
            "dateMiseEnService": None,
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

    async def test_create_pdl_propane_full(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "123456",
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "123456",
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

    async def test_create_pdl_gaznaturel_in_m3(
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json={
                "opId": str(pdl_hierarchy["op"].id),
                "typeEnergie": "gaz_naturel",
                "pdlIdentifier": "12345678901235",
                "unit": "m3",
                "distribution": {"items": []},
            },
        )
        assert response.status_code == 201, response.content
        assert response.json()["unit"] == "m3"

        pdl = await integration_db_session.scalar(
            select(PDL).where(PDL.id == uuid.UUID(response.json()["id"]))
        )
        assert pdl.unit == "m3"

    async def test_create_pdl_gaznaturel_rejects_unit_outside_m3_and_kwh(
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json={
                "opId": str(pdl_hierarchy["op"].id),
                "typeEnergie": "gaz_naturel",
                "pdlIdentifier": "12345678901235",
                "unit": "kg",
                "distribution": {"items": []},
            },
        )
        assert response.status_code == 422, response.content

    async def test_create_pdl_propane_minimal(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "123456",
            "unit": "kg",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "propane",
            "pdlIdentifier": "123456",
            "unit": "kg",
            "customIdentifier": None,
            "position": None,
            "description": None,
            "contrat": {
                "identifiant": None,
                "fournisseur": None,
                "dateDebut": None,
                "dateFin": None,
            },
            "volumeDeStockage": None,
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

    async def test_create_invalid_site(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
    ):
        """Test creating a PDL with a non-existent OP returns 422 (permission check fails)."""
        bad_op_id = str(uuid.uuid4())

        payload = {
            "opId": bad_op_id,
            "typeEnergie": "propane",
            "pdlIdentifier": "123456",
            "unit": "kg",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "loc": ["body", "opId"],
                    "msg": f"Organisme public avec l'id {bad_op_id} introuvable",
                    "type": "value_error.authorization",
                }
            ]
        }

    async def test_create_invalid_type_energie(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # User needs a role to pass authorization before Pydantic validation kicks in
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "invalid",
            "pdlIdentifier": "123456",
            "unit": "kg",
            "distribution": {
                "items": [],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422
        assert response.json() == {
            "detail": "Type d'énergie inconnu: invalid",
        }

    async def test_create_pdl_duplicate_identifier_returns_409(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "99999999999999",
            "distribution": {
                "items": [],
            },
        }

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        # Second creation with same identifier and energy class should return 409
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 409
        assert "99999999999999" in response.json()["message"]

    async def test_create_distribution_with_0_percentage(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 45,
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

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201

        created_object_id = response.json()["id"]

        expected_result = {
            "id": created_object_id,
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
            "unit": "kwh",
            "customIdentifier": None,
            "position": None,
            "description": None,
            "contrat": {
                "identifiant": None,
                "fournisseur": None,
                "dateDebut": None,
                "dateFin": None,
                "tarif": None,
                "puissanceSouscrite": None,
            },
            "marqueModele": None,
            "dateMiseEnService": None,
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
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "batimentName": "Test Batiment 001",
                                "percentage": 45,
                            },
                            {
                                "batimentId": str(pdl_hierarchy["bat2"].id),
                                "batimentName": "Test Batiment 002",
                                "percentage": 0,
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


class TestDistributionPDLAdvanced:
    async def test_create_distribution_batiments_multi_site(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # batiments mode with batiments from 2 distinct sites of the same OP.
        # Expectations:
        # - distribution_pdl has 2 rows, both with batiment_id set, distinct site_id
        # - response groups batiments under each parent site item
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )
        bat3 = await BatimentFactory.create(
            session=integration_db_session, site=site2, nom="Test Batiment 003"
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901299",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 40,
                            },
                        ],
                    },
                    {
                        "siteId": str(site2.id),
                        "batiments": [
                            {"batimentId": str(bat3.id), "percentage": 30},
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201, response.content
        body = response.json()
        # Each site is its own group in the hierarchical response; batiments live
        # under their parent site item rather than a flat items[] list.
        sites_index = {item["siteId"]: item for item in body["distribution"]["items"]}
        assert set(sites_index) == {
            str(pdl_hierarchy["site"].id),
            str(site2.id),
        }
        site1_bats = {
            (b["batimentId"], b["percentage"])
            for b in sites_index[str(pdl_hierarchy["site"].id)]["batiments"]
        }
        site2_bats = {
            (b["batimentId"], b["percentage"])
            for b in sites_index[str(site2.id)]["batiments"]
        }
        # bat2 has no distribution row but belongs to site1: completed at read
        # time with percentage 0.
        assert site1_bats == {
            (str(pdl_hierarchy["bat1"].id), 40),
            (str(pdl_hierarchy["bat2"].id), 0),
        }
        assert site2_bats == {(str(bat3.id), 30)}
        # No site-level percentage when batiments are listed.
        assert all(item["percentage"] is None for item in body["distribution"]["items"])

        # DB state: 2 rows in distribution_pdl with distinct site_id
        rows = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == body["id"])
                )
            )
            .scalars()
            .all()
        )
        assert {r.site_id for r in rows} == {pdl_hierarchy["site"].id, site2.id}
        assert all(r.batiment_id is not None for r in rows)

    async def test_create_distribution_sites_multi_site(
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
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901298",
            "distribution": {
                "items": [
                    {"siteId": str(pdl_hierarchy["site"].id), "percentage": 70},
                    {"siteId": str(site2.id), "percentage": 30},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201, response.content
        body = response.json()
        # Sites-mode: each item exposes a percentage; batiments are completed
        # at read time with the site's buildings (percentage 0).
        assert all(
            item["percentage"] is not None for item in body["distribution"]["items"]
        )
        assert all(
            bat["percentage"] == 0
            for item in body["distribution"]["items"]
            for bat in item["batiments"]
        )
        rows = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == body["id"])
                )
            )
            .scalars()
            .all()
        )
        assert all(r.batiment_id is None for r in rows)
        assert {(r.site_id, r.percentage) for r in rows} == {
            (pdl_hierarchy["site"].id, 70),
            (site2.id, 30),
        }

    async def test_create_distribution_rejects_0_percentage_site(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a sites-mode distribution where one selected site is at 0 %
        WHEN the PDL is created
        THEN the request is rejected (a selected site must be served) and
        nothing is persisted (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901299",
            "distribution": {
                "items": [
                    {"siteId": str(pdl_hierarchy["site"].id), "percentage": 70},
                    {"siteId": str(site2.id), "percentage": 0},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422, response.content

        rows = (
            (
                await integration_db_session.execute(
                    select(PDL).where(PDL.pdl_identifier == "12345678901299")
                )
            )
            .scalars()
            .all()
        )
        assert rows == []

    async def test_create_distribution_rejects_site_with_all_batiments_at_0(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a batiments-mode distribution where every batiment of a
        selected site is at 0 %
        WHEN the PDL is created
        THEN the request is rejected: each selected site needs at least one
        batiment above 0 % (IS-2020)
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901299",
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
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422, response.content

    async def test_create_distribution_rejects_sum_over_100_batiments(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909000",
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
                                "percentage": 30,
                            },
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422

    async def test_create_distribution_rejects_sum_over_100_sites(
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
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )
        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909001",
            "distribution": {
                "items": [
                    {"siteId": str(pdl_hierarchy["site"].id), "percentage": 80},
                    {"siteId": str(site2.id), "percentage": 30},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422

    async def test_create_distribution_rejects_mode_mixing(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # One site with batiments + another site with flat percentage = mixed mode.
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )
        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909002",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 40,
                            },
                        ],
                    },
                    {"siteId": str(site2.id), "percentage": 30},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422

    async def test_create_distribution_rejects_both_percentage_and_batiments(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909003",
            "distribution": {
                "items": [
                    {
                        "siteId": str(pdl_hierarchy["site"].id),
                        "percentage": 50,
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 40,
                            },
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422

    async def test_create_distribution_rejects_neither_percentage_nor_batiments(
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
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909004",
            "distribution": {
                "items": [
                    {"siteId": str(pdl_hierarchy["site"].id)},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 422

    async def test_distribution_returns_unfilled_batiments_with_zero_percentage(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # Batiments mode with only bat1 filled: the response must still list
        # bat2 (same site, no distribution row) with percentage 0, on both
        # the creation response and a subsequent GET.
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909005",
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
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201, response.content
        body = response.json()

        expected_items = [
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
        assert body["distribution"]["items"] == expected_items

        # Only the filled batiment is persisted; bat2 is completed at read time.
        rows = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == body["id"])
                )
            )
            .scalars()
            .all()
        )
        assert {(r.site_id, r.batiment_id, r.percentage) for r in rows} == {
            (pdl_hierarchy["site"].id, pdl_hierarchy["bat1"].id, 60),
        }

        get_response = await authenticated_async_client.get(
            build_api_url(f"pdls/{body['id']}")
        )
        assert get_response.status_code == 200
        assert get_response.json()["distribution"]["items"] == expected_items

    async def test_distribution_sites_mode_returns_site_batiments(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # Sites mode: the site item carries its percentage AND the full list
        # of the site's batiments, all with percentage 0.
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909006",
            "distribution": {
                "items": [
                    {"siteId": str(pdl_hierarchy["site"].id), "percentage": 70},
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 201, response.content
        assert response.json()["distribution"]["items"] == [
            {
                "siteId": str(pdl_hierarchy["site"].id),
                "siteName": "Test Site 001",
                "percentage": 70,
                "batiments": [
                    {
                        "batimentId": str(pdl_hierarchy["bat1"].id),
                        "batimentName": "Test Batiment 001",
                        "percentage": 0,
                    },
                    {
                        "batimentId": str(pdl_hierarchy["bat2"].id),
                        "batimentName": "Test Batiment 002",
                        "percentage": 0,
                    },
                ],
            },
        ]

    async def test_create_distribution_rejects_batiment_under_wrong_site(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        # bat1 belongs to pdl_hierarchy["site"], but the payload declares it
        # under site2 — the controller must reject this with 404.
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        site2 = await SiteFactory.create(
            session=integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            nom="Test Site 002",
        )
        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678909005",
            "distribution": {
                "items": [
                    {
                        "siteId": str(site2.id),
                        "batiments": [
                            {
                                "batimentId": str(pdl_hierarchy["bat1"].id),
                                "percentage": 40,
                            },
                        ],
                    },
                ],
            },
        }
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=payload,
        )
        assert response.status_code == 404
