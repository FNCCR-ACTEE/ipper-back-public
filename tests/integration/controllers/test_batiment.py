from datetime import date
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from sqlalchemy import exists, func, select

from app.enums.role import RoleEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.models.batiment import Batiment
from app.models.consommation_pdl import ConsommationPDL
from app.models.pdl import PDL, DistributionPDL
from app.services.site import (
    recompute_site_computed_fields,
    recompute_total_site_surface,
)

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url
from tests.utils.sql import record_sql_statements, selects_column


class TestListBatiments:
    async def test_get_batiments_by_site(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test d'intégration pour l'endpoint GET /batiments?siteId={site_id}"""
        # Arrange - Créer les données de test
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        # Raison sociale = organisme_public.nom du SIREN : on crée les organismes
        # référencés par les deux bâtiments pour vérifier la résolution.
        await OrganismePublicFactory.create(
            session=integration_db_session, id="237500079", nom="Ile-de-France"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, id="219400801", nom="Vincennes"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, id="219200466", nom="Malakoff"
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
            siren_proprietaire="237500079",
            siren_occupant="219400801",
        )
        rnb1 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment1,
        )
        rnb2 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment1,
        )
        batiment2 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Beta",
            surface_plancher=150,
            siren_proprietaire="219200466",
            siren_occupant=None,
        )

        site3 = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test Externe"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site3,
            nom="Bâtiment Gamma",
            surface_plancher=150,
        )

        # Act - Appeler l'endpoint
        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )

        expected_response = {
            "items": [
                {
                    "id": str(batiment1.id),
                    "siteId": str(site.id),
                    "nom": "Bâtiment Alpha",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": batiment1.siren_proprietaire,
                    "sirenOccupant": batiment1.siren_occupant,
                    "raisonSocialeProprietaire": "Ile-de-France",
                    "raisonSocialeOccupant": "Vincennes",
                    "estOccupationTotale": True,
                    "surfacePlancher": 100,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "estChauffeRefroidi": True,
                    "rnbs": [
                        {"rnbId": rnb1.rnb_id},
                        {"rnbId": rnb2.rnb_id},
                    ],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-1.176199573286626, 45.7599782371272],
                                    [-1.176344131964271, 45.75996476480744],
                                    [-1.176323509201114, 45.75981132982842],
                                    [-1.17617475679635, 45.759820448783486],
                                    [-1.176199573286626, 45.7599782371272],
                                ]
                            ]
                        ],
                    },
                    "adressePrincipale": {
                        "cleInteropBan": batiment1.adresse_principale.cle_interop_ban,
                        "codeInsee": "75056",
                        "codePostal": "75001",
                        "nomCommune": "Paris",
                        "nomVoie": batiment1.adresse_principale.nom_voie,
                        "numero": int(batiment1.adresse_principale.numero),
                        "rep": None,
                        "nomLieuDit": None,
                        "position": {
                            "type": "Point",
                            "coordinates": [2.4255611, 48.8481729],
                        },
                    },
                    "adresseImport": None,
                    "adresseManuelle": None,
                    "rnbsImport": None,
                    "hpe": {
                        "niveauHpe": "non_renseigne",
                        "referenceAudit": None,
                        "dateRealisationAudit": None,
                        "dateEnvisageeAtteinteHpe": None,
                        "dateAtteinteHpe": None,
                    },
                },
                {
                    "id": str(batiment2.id),
                    "siteId": str(site.id),
                    "nom": "Bâtiment Beta",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": batiment2.siren_proprietaire,
                    "sirenOccupant": batiment2.siren_occupant,
                    "raisonSocialeProprietaire": "Malakoff",
                    "raisonSocialeOccupant": None,
                    "estOccupationTotale": True,
                    "surfacePlancher": 150,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "estChauffeRefroidi": True,
                    "rnbs": [],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-1.176199573286626, 45.7599782371272],
                                    [-1.176344131964271, 45.75996476480744],
                                    [-1.176323509201114, 45.75981132982842],
                                    [-1.17617475679635, 45.759820448783486],
                                    [-1.176199573286626, 45.7599782371272],
                                ]
                            ]
                        ],
                    },
                    "adressePrincipale": {
                        "cleInteropBan": batiment2.adresse_principale.cle_interop_ban,
                        "codeInsee": "75056",
                        "codePostal": "75001",
                        "nomCommune": "Paris",
                        "nomVoie": batiment2.adresse_principale.nom_voie,
                        "numero": int(batiment2.adresse_principale.numero),
                        "rep": None,
                        "nomLieuDit": None,
                        "position": {
                            "type": "Point",
                            "coordinates": [2.4255611, 48.8481729],
                        },
                    },
                    "adresseImport": None,
                    "adresseManuelle": None,
                    "rnbsImport": None,
                    "hpe": {
                        "niveauHpe": "non_renseigne",
                        "referenceAudit": None,
                        "dateRealisationAudit": None,
                        "dateEnvisageeAtteinteHpe": None,
                        "dateAtteinteHpe": None,
                    },
                },
            ],
            "total": 2,
        }

        assert response.status_code == 200
        assert response.json() == expected_response

    async def test_get_batiments_by_site_id_empty(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test de l'endpoint avec un site sans bâtiments"""
        # Arrange - Créer un site sans bâtiments
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Empty"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Vide"
        )

        # Act
        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )

        # Assert
        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_get_batiments_by_site_id_not_found(
        self, authenticated_async_client, integration_db_session
    ):
        """Test de l'endpoint avec un site inexistant"""
        # Arrange - Utiliser un UUID aléatoire

        fake_site_id = uuid4()

        # Act
        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={fake_site_id!s}")
        )

        # Assert
        assert response.status_code == 422
        data = response.json()
        assert data["detail"][0]["loc"] == ["query", "siteId"]
        assert data["detail"][0]["type"] == "value_error.authorization"

    async def test_get_batiments_by_site_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test getting batiments without permission returns 422."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )
        assert response.status_code == 422

    async def test_get_batiments_include_emprises_false_omits_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /batiments?siteId=...&includeEmprises=false
        THEN the item is returned without an emprise key
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Batiment No Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site No Emprise"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment No Emprise"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}&includeEmprises=false")
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert "emprise" not in body["items"][0]

    async def test_get_batiments_default_keeps_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /batiments?siteId=... without includeEmprises (default true)
        THEN the item keeps its emprise (backward-compatible)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Batiment With Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site With Emprise"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment With Emprise"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["emprise"] is not None
        assert item["emprise"]["type"] == "MultiPolygon"

    async def test_get_batiments_include_emprises_toggles_the_selected_columns(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /batiments?siteId=... is called with and without includeEmprises=false
        THEN only the default call selects the emprise column
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Batiment Defer Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Defer Emprise"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment Defer Emprise"
        )

        with record_sql_statements(integration_engine) as without_emprise:
            response = await authenticated_async_client.get(
                build_api_url(f"batiments?siteId={site.id!s}&includeEmprises=false")
            )
        assert response.status_code == 200

        with record_sql_statements(integration_engine) as with_emprise:
            response = await authenticated_async_client.get(
                build_api_url(f"batiments?siteId={site.id!s}")
            )
        assert response.status_code == 200

        # The qualified name targets the batiment column: the authorization
        # dependency loads other tables (site, OP) that carry their own emprise.
        assert not selects_column(without_emprise, "batiment.emprise")
        assert selects_column(with_emprise, "batiment.emprise")

    async def test_get_batiments_include_emprises_false_from_a_fresh_session(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a bâtiment unknown to the session identity map
        WHEN GET /batiments?siteId=...&includeEmprises=false
        THEN the item is served without touching the deferred emprise column
        (production path: nothing is preloaded, so a lazy load would raise)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Batiment Fresh Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Fresh Emprise"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment Fresh Emprise"
        )
        site_id = str(site.id)
        integration_db_session.expunge_all()

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site_id}&includeEmprises=false")
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["nom"] == "Bâtiment Fresh Emprise"
        assert "emprise" not in item


class TestListUsages:
    """GET /batiments/usages — referentiel of the building usages."""

    URL = build_api_url("batiments/usages")

    async def test_every_enum_member_is_returned_with_its_label(
        self, authenticated_async_client
    ):
        """
        GIVEN the UsageBatimentEnum, its labels and its display tokens
        WHEN listing the usages
        THEN every member is returned once with label, icon and bare colour
        """
        response = await authenticated_async_client.get(self.URL)

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == len(UsageBatimentEnum)
        assert len(body["items"]) == len(UsageBatimentEnum)
        assert {item["id"] for item in body["items"]} == {
            usage.value for usage in UsageBatimentEnum
        }
        assert all(item["libelle"] for item in body["items"])
        assert all(item["icone"] for item in body["items"])
        assert all(item["couleur"] for item in body["items"])
        assert not any(item["couleur"].startswith("var(") for item in body["items"]), (
            "la couleur est un token nu, sans l'enveloppe var(--…)"
        )
        assert {
            "id": "administratif",
            "libelle": "Administratif et bureaux",
            "icone": "admin_office",
            "couleur": "other-light-wood",
        } in body["items"]
        assert body["total"] == 29
        assert {
            "id": "commerce",
            "libelle": "Commerce",
            "icone": "shop",
            "couleur": "signal-error-70",
        } in body["items"]
        assert {
            "id": "etablissements_sanitaires",
            "libelle": "Établissement sanitaire (dont hôpitaux)",
            "icone": "medical_services",
            "couleur": "other-sunset",
        } in body["items"]

    async def test_route_is_not_shadowed_by_the_batiment_id_route(
        self, authenticated_async_client
    ):
        """
        GIVEN /batiments/{bat_id} declared on the same router
        WHEN calling /batiments/usages
        THEN the referentiel answers 200, not a 422 on an invalid UUID
        """
        response = await authenticated_async_client.get(self.URL)

        assert response.status_code == 200, response.content

    async def test_requires_authentication(self, async_integration_client):
        """
        GIVEN no credentials
        WHEN listing the usages
        THEN the route answers 401
        """
        async_integration_client.headers.pop("Authorization", None)

        response = await async_integration_client.get(self.URL)

        assert response.status_code == 401


class TestUpdateBatiment:
    async def test_patch_accepts_commerce_usage(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a building of an OP the user can edit
        WHEN patching its usage to "commerce"
        THEN the usage is accepted and returned
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"usagePrincipal": "commerce"},
        )

        assert response.status_code == 200, response.content
        assert response.json()["usagePrincipal"] == "commerce"

    async def test_update_batiment(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # Arrange - Créer les données de test
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        await OrganismePublicFactory.create(
            session=integration_db_session, id="237500079", nom="Ile-de-France"
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
            adresse_principale=adresse,
        )
        rnb1 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment1,
        )
        rnb2 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment1,
        )

        new_adresse = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "nom": "New name",
            "usagePrincipal": "autres",
            "anneeConstruction": 1900,
            "sirenProprietaire": "237500079",
            "sirenOccupant": "237500079",
            "estOccupationTotale": False,
            "surfacePlancher": 25,
            "surfaceChauffee": None,
            "surfaceRefroidie": None,
            "estChauffeRefroidi": False,
            "adressePrincipale": new_adresse.cle_interop_ban,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment1.id}"),
            json=payload,
        )
        assert response.status_code == 200

        expected_result = {
            "id": str(batiment1.id),
            "siteId": str(site.id),
            "nom": "New name",
            "usagePrincipal": "autres",
            "anneeConstruction": 1900,
            "sirenProprietaire": "237500079",
            "sirenOccupant": "237500079",
            "raisonSocialeProprietaire": "Ile-de-France",
            "raisonSocialeOccupant": "Ile-de-France",
            "estOccupationTotale": False,
            "surfacePlancher": 25,
            "surfaceChauffee": None,
            "surfaceRefroidie": None,
            "estChauffeRefroidi": False,
            "rnbs": [
                {"rnbId": rnb1.rnb_id},
                {"rnbId": rnb2.rnb_id},
            ],
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [-1.176199573286626, 45.7599782371272],
                            [-1.176344131964271, 45.75996476480744],
                            [-1.176323509201114, 45.75981132982842],
                            [-1.17617475679635, 45.759820448783486],
                            [-1.176199573286626, 45.7599782371272],
                        ]
                    ]
                ],
            },
            "adressePrincipale": {
                "cleInteropBan": new_adresse.cle_interop_ban,
                "codeInsee": new_adresse.code_insee,
                "codePostal": new_adresse.code_postal,
                "nomCommune": new_adresse.nom_commune,
                "nomVoie": new_adresse.nom_voie,
                "numero": int(new_adresse.numero),
                "rep": new_adresse.rep,
                "nomLieuDit": None,
                "position": {
                    "type": "Point",
                    "coordinates": [2.4255611, 48.8481729],
                },
            },
            "adresseImport": None,
            "adresseManuelle": None,
            "rnbsImport": None,
            "hpe": {
                "niveauHpe": "non_renseigne",
                "referenceAudit": None,
                "dateRealisationAudit": None,
                "dateEnvisageeAtteinteHpe": None,
                "dateAtteinteHpe": None,
            },
        }

        assert response.json() == expected_result

    async def test_update_batiment_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test updating a batiment without permission returns 404."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
        )

        payload = {
            "nom": "New name",
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment1.id}"),
            json=payload,
        )
        assert response.status_code == 404

    async def test_update_batiment_updates_site_total_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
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
            nom="Site de Test",
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Beta",
            surface_plancher=150,
        )
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()

        payload = {
            "nom": "Bâtiment Alpha",  # nom is mandatory in BatimentUpdate
            "surfacePlancher": 50,
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment1.id}"),
            json=payload,
        )
        assert response.status_code == 200

        await integration_db_session.refresh(site)
        assert site.surface_totale == 200

    async def test_update_batiment_invalid_cle_interop_ban(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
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
            nom="Site de Test",
        )
        adresse = await AdresseFactory.create(
            session=integration_db_session, cle_interop_ban="0000_0000_0000"
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            adresse_principale=adresse,
        )

        new_cle_interop_ban = "1111_1111_1111"

        # Mock the referentiel read to return nothing (address not found)
        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value={}),
            ),
        ):
            payload = {
                "adressePrincipale": new_cle_interop_ban,
            }
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment1.id}"),
                json=payload,
            )
        assert response.status_code == 422, response.content
        body = response.json()
        assert body["message"] == (
            f"Aucune adresse ne correspond à la clé {new_cle_interop_ban}"
        )
        assert body["name"] == "AdresseNotFoundError"
        assert body["status_code"] == 422
        assert body["detail"] == [
            {
                "type": "value_error.adresse_not_found",
                "loc": ["body", "adressePrincipale"],
                "msg": f"Aucune adresse ne correspond à la clé {new_cle_interop_ban}",
                "input": new_cle_interop_ban,
            }
        ]

    async def test_update_batiment_with_new_address_str(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment with no address
        WHEN PATCH with a cle_interop_ban string (address already in DB)
        THEN the address is linked and the batiment is updated (200)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Address"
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
            nom="Site de Test",
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment sans adresse",
        )
        _ = await AdresseFactory.create(
            session=integration_db_session,
            cle_interop_ban="92025_0159_00005_d",
            numero=5,
            nom_voie="Rue Auguste Renoir",
            code_postal="92700",
            code_insee="92025",
            nom_commune="Colombes",
        )

        payload = {
            "adressePrincipale": "92025_0159_00005_d",
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content
        assert (
            response.json()["adressePrincipale"]["cleInteropBan"]
            == "92025_0159_00005_d"
        )
        assert response.json()["adressePrincipale"]["nomCommune"] == "Colombes"

    async def test_update_batiment_manual_address_clears_ban_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment with a BAN address
        WHEN PATCH with adresseManuelle
        THEN the manual address is stored and the BAN address is cleared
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
        site = await SiteFactory.create(session=integration_db_session, op=op)
        adresse = await AdresseFactory.create(session=integration_db_session)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site, adresse_principale=adresse
        )
        batiment_id = batiment.id

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment_id}"),
            json={"adresseManuelle": "Ferme du Haut"},
        )

        assert response.status_code == 200, response.content
        assert response.json()["adresseManuelle"] == "Ferme du Haut"
        assert response.json()["adressePrincipale"] is None

    async def test_update_batiment_manual_address_clears_import_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment holding an import address not recognized by BAN
        WHEN PATCH with adresseManuelle (the import address reconfirmed)
        THEN the manual address is stored and the import address is cleared,
             rnbsImport being left untouched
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
        site = await SiteFactory.create(session=integration_db_session, op=op)
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            adresse_principale=None,
            adresse_label_import="5 Rue Fallback",
            code_postal_import="33000",
            nom_commune_import="Bordeaux",
            rnbs_import="RNB_FB_001",
        )
        batiment_id = batiment.id

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment_id}"),
            json={"adresseManuelle": "5 Rue Fallback 33000 Bordeaux"},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adresseManuelle"] == "5 Rue Fallback 33000 Bordeaux"
        assert data["adresseImport"] is None
        assert data["adressePrincipale"] is None
        assert data["rnbsImport"] == "RNB_FB_001"

    async def test_update_batiment_ban_address_clears_manual_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment with a manual address
        WHEN PATCH with a cle_interop_ban
        THEN the BAN address is linked and the manual address is cleared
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
        site = await SiteFactory.create(session=integration_db_session, op=op)
        adresse = await AdresseFactory.create(session=integration_db_session)
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            adresse_principale=None,
            adresse_manuelle="Ferme du Haut",
        )
        batiment_id = batiment.id

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment_id}"),
            json={"adressePrincipale": adresse.cle_interop_ban},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adressePrincipale"]["cleInteropBan"] == adresse.cle_interop_ban
        assert data["adresseManuelle"] is None

    async def test_update_batiment_ban_and_manual_address_rejected(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment
        WHEN PATCH with both adressePrincipale and adresseManuelle
        THEN the request is rejected (422)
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
        site = await SiteFactory.create(session=integration_db_session, op=op)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site
        )
        batiment_id = batiment.id

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment_id}"),
            json={
                "adressePrincipale": "92040_0000_9999",
                "adresseManuelle": "Ferme du Haut",
            },
        )

        assert response.status_code == 422

    async def test_update_batiment_clear_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A batiment with RNBs
        WHEN: PATCH with rnbs=null
        THEN: 422 with the loc of the field, and the RNBs are kept: an explicit
              null must never wipe the rows silently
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
            nom="Test Site",
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Test Batiment",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="RNB123"
        )
        await integration_db_session.commit()

        # Try to clear RNBs by sending null
        payload = {"nom": "Test Batiment", "rnbs": None}
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json=payload,
        )
        assert response.status_code == 422, response.content
        detail = response.json()["detail"]
        assert detail[0]["type"] == "value_error.none_forbidden"
        assert detail[0]["loc"] == ["body", "rnbs"]

        # Verify the RNB row is still there
        from sqlalchemy import func, select

        from app.models.batiment import BatimentRNB

        stmt = (
            select(func.count())
            .select_from(BatimentRNB)
            .where(BatimentRNB.batiment_id == batiment.id)
        )
        count = (await integration_db_session.execute(stmt)).scalar()
        assert count == 1

    async def test_update_batiment_emprise_and_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A batiment
        WHEN: PATCH with emprise and rnbs
        THEN: Both emprise and rnbs are updated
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
            nom="Test Site",
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Test Batiment",
        )
        await BatimentRNBFactory.create(
            session=integration_db_session, batiment=batiment, rnb_id="OLD_RNB"
        )
        await integration_db_session.commit()

        new_emprise = {
            "type": "MultiPolygon",
            "coordinates": [[[[2, 48], [3, 48], [3, 49], [2, 49], [2, 48]]]],
        }
        new_rnbs = ["NEW_RNB_1", "NEW_RNB_2"]

        payload = {
            "nom": "Test Batiment",  # nom is mandatory in BatimentUpdate
            "emprise": new_emprise,
            "rnbs": new_rnbs,
        }
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json=payload,
        )
        assert response.status_code == 200
        data = response.json()

        # Verify emprise in response
        assert data["emprise"] == new_emprise

        # Verify rnbs in response
        rnb_ids = {r["rnbId"] for r in data["rnbs"]}
        assert rnb_ids == set(new_rnbs)

        # Verify in database
        from app.models.batiment import BatimentRNB

        await integration_db_session.refresh(batiment)
        assert batiment.emprise is not None

        stmt = select(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
        result = await integration_db_session.execute(stmt)
        rnbs_in_db = result.scalars().all()
        assert len(rnbs_in_db) == 2
        rnb_ids_db = {r.rnb_id for r in rnbs_in_db}
        assert rnb_ids_db == set(new_rnbs)


class TestUpdateBatimentSirenValidation:
    """Integration tests for SIREN format + existence validation on PATCH."""

    async def _make_batiment(self, db, user):
        op = await OrganismePublicFactory.create(session=db, nom="Test OP SIREN")
        _ = await UserRoleFactory.create(
            session=db, organisme_public=op, user=user, role=RoleEnum.editor
        )
        site = await SiteFactory.create(session=db, op=op, nom="Site SIREN")
        adresse = await AdresseFactory.create(session=db)
        batiment = await BatimentFactory.create(
            session=db,
            site=site,
            nom="Bâtiment SIREN",
            surface_plancher=100,
            adresse_principale=adresse,
        )
        return batiment

    async def test_patch_rejects_invalid_siren_format(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a PATCH /batiments/{id} with a malformed siren_occupant
        WHEN the endpoint is called
        THEN it responds with HTTP 422.
        """
        # GIVEN
        batiment = await self._make_batiment(integration_db_session, new_user)

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"sirenOccupant": "not-a-siren"},
        )

        # THEN
        assert response.status_code == 422

    async def test_patch_accepts_siren_in_db(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
        mock_lookup_siren_external,
    ):
        """
        GIVEN a PATCH /batiments/{id} with a siren_occupant present in the DB
        WHEN the endpoint is called
        THEN it responds with HTTP 200 and does not call the external API.
        """
        # GIVEN
        batiment = await self._make_batiment(integration_db_session, new_user)
        existing_op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Existing OP"
        )

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"sirenOccupant": existing_op.id},
        )

        # THEN
        assert response.status_code == 200, response.content
        mock_lookup_siren_external.assert_not_called()

    async def test_patch_returns_503_when_external_api_unavailable(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a PATCH with a SIREN not in DB and the external API failing
        WHEN the endpoint is called
        THEN it responds with HTTP 503.
        """
        # GIVEN
        batiment = await self._make_batiment(integration_db_session, new_user)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(side_effect=httpx.ConnectError("boom")),
        ):
            # WHEN
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment.id}"),
                json={"sirenOccupant": "111111118"},
            )

        # THEN
        assert response.status_code == 503

    async def test_patch_returns_422_when_siren_not_found_anywhere(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a PATCH with a SIREN missing in DB and not found by external API
        WHEN the endpoint is called
        THEN it responds with HTTP 422 SirenNotFoundError.
        """
        # GIVEN
        batiment = await self._make_batiment(integration_db_session, new_user)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=None),
        ):
            # WHEN
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment.id}"),
                json={"sirenOccupant": "999999998"},
            )

        # THEN
        assert response.status_code == 422

    async def test_patch_clearing_unrelated_field_skips_siren_check(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
        mock_lookup_siren_external,
    ):
        """
        GIVEN a PATCH that does not include any siren field
        WHEN the endpoint is called
        THEN the SIREN existence check is not triggered.
        """
        # GIVEN
        batiment = await self._make_batiment(integration_db_session, new_user)

        # WHEN
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"nom": "Renommé"},
        )

        # THEN
        assert response.status_code == 200, response.content
        mock_lookup_siren_external.assert_not_called()


class TestDeleteBatiment:
    async def test_delete_batiment(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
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
            nom="Site de Test",
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
        )
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{batiment1.id!s}"),
        )
        assert response.status_code == 200, response.content
        assert response.json() == {
            "pdlsSupprimes": [],
            "pdlsDissocies": [],
            "pdlsBasculesModeSite": [],
            "pdlsOrphelins": [],
        }

        ###
        # Validate that the batiment is no longer present
        ###
        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )
        assert response.status_code == 200
        assert response.json()["items"] == []

        ###
        # Validate that site.surface_totale is recomputed after deletion
        ###
        await integration_db_session.refresh(site)
        assert site.surface_totale == 0  # 0 = no batiments left
        assert site.surfaces_manquantes is None

    async def test_delete_batiment_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test deleting a batiment without permission returns 404."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site de Test",
        )
        batiment1 = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Alpha",
            surface_plancher=100,
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{batiment1.id!s}"),
        )
        assert response.status_code == 404


class TestUpdateBatimentHpe:
    """Tests d'intégration pour les champs HPE dans l'endpoint PATCH /batiments/{id}"""

    async def test_patch_batiment_with_hpe_en_cours(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test PATCH /batiments/{id} avec statut HPE 'en_cours'."""
        # Arrange
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Test HPE",
            niveau_hpe="non_renseigne",
        )

        payload = {
            "hpe": {
                "niveauHpe": "en_cours",
                "referenceAudit": "AUDIT-2024-001",
                "dateRealisationAudit": "2024-01-15",
                "dateEnvisageeAtteinteHpe": "2025-06-30",
            },
        }

        # Act
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json=payload,
        )

        # Assert
        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["hpe"] is not None
        assert data["hpe"]["niveauHpe"] == "en_cours"
        assert data["hpe"]["referenceAudit"] == "AUDIT-2024-001"
        assert data["hpe"]["dateRealisationAudit"] is not None
        assert data["hpe"]["dateEnvisageeAtteinteHpe"] is not None
        assert data["hpe"]["dateAtteinteHpe"] is None

        # Vérifier dans la base de données
        await integration_db_session.refresh(batiment)
        assert batiment.niveau_hpe == "en_cours"
        assert batiment.reference_audit == "AUDIT-2024-001"

    async def test_patch_batiment_with_hpe_atteint(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test PATCH /batiments/{id} avec statut HPE 'atteint'."""
        # Arrange
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Test HPE",
            niveau_hpe="en_cours",
            reference_audit="AUDIT-2024-001",
            date_realisation_audit=date(2024, 1, 15),
            date_envisagee_atteinte_hpe=date(2025, 6, 30),
        )

        payload = {
            "hpe": {
                "niveauHpe": "atteint",
                "dateAtteinteHpe": "2025-01-10",
            },
        }

        # Act
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json=payload,
        )

        # Assert
        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["hpe"] is not None
        assert data["hpe"]["niveauHpe"] == "atteint"
        assert data["hpe"]["dateAtteinteHpe"] is not None

        # Vérifier dans la base de données
        await integration_db_session.refresh(batiment)
        assert batiment.niveau_hpe == "atteint"
        assert batiment.date_atteinte_hpe is not None

    async def test_patch_batiment_hpe_en_cours_without_details_is_accepted(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test statut HPE 'en_cours' accepté sans référence d'audit ni dates."""
        # Arrange
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Test HPE",
        )

        # Only the status, none of the optional details
        payload = {
            "hpe": {
                "niveauHpe": "en_cours",
            },
        }

        # Act
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json=payload,
        )

        # Assert - the status is stored, the details stay empty
        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["hpe"]["niveauHpe"] == "en_cours"
        assert data["hpe"]["referenceAudit"] is None
        assert data["hpe"]["dateRealisationAudit"] is None
        assert data["hpe"]["dateEnvisageeAtteinteHpe"] is None

    async def test_patch_batiment_hpe_atteint_without_date_is_accepted(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test statut HPE 'atteint' accepté sans date d'atteinte."""
        # Arrange
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Test HPE",
        )

        # Only the status, no date
        payload = {
            "hpe": {
                "niveauHpe": "atteint",
            },
        }

        # Act
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json=payload,
        )

        # Assert - the status is stored without a date
        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["hpe"]["niveauHpe"] == "atteint"
        assert data["hpe"]["dateAtteinteHpe"] is None
        await integration_db_session.refresh(batiment)
        assert batiment.niveau_hpe == "atteint"
        assert batiment.date_atteinte_hpe is None

    async def test_get_batiment_includes_hpe(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Test GET /batiments?siteId={id} retourne les champs HPE."""
        # Arrange
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site de Test"
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Test HPE",
            niveau_hpe="atteint",
            date_atteinte_hpe=date(2025, 1, 10),
        )

        # Act
        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["items"][0]["hpe"] is not None
        assert data["items"][0]["hpe"]["niveauHpe"] == "atteint"
        assert data["items"][0]["hpe"]["dateAtteinteHpe"] is not None


class TestUpdateBatimentSurfaceChauffee:
    """Tests d'intégration pour la surface chauffée."""

    async def _make_batiment(self, db, user, surface_plancher=200.0):
        op = await OrganismePublicFactory.create(
            session=db, nom="Test OP Surface Chauffée"
        )
        _ = await UserRoleFactory.create(
            session=db,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=db, op=op, nom="Site Surface Chauffée")
        batiment = await BatimentFactory.create(
            session=db,
            site=site,
            nom="Bâtiment Test",
            surface_plancher=surface_plancher,
        )
        return batiment

    async def test_patch_surface_chauffee_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200
        WHEN: PATCH surface_chauffee = 190
        THEN: 200 OK, surface_chauffee = 190
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 190},
        )
        assert response.status_code == 200
        assert response.json()["surfaceChauffee"] == 190
        assert response.json()["surfacePlancher"] == 200

    async def test_patch_surface_chauffee_equal_plancher(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200
        WHEN: PATCH surface_chauffee = 200
        THEN: 200 OK (égalité autorisée)
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 200},
        )
        assert response.status_code == 200
        assert response.json()["surfaceChauffee"] == 200

    async def test_patch_surface_chauffee_gt_plancher_rejected(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200
        WHEN: PATCH surface_chauffee = 250 (> surface_plancher)
        THEN: 422, message d'erreur explicite
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 250},
        )
        assert response.status_code == 422
        assert "Ne peut pas être supérieure" in response.json()["message"]

    async def test_patch_surface_chauffee_null_clears_value(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_chauffee = 150
        WHEN: PATCH surface_chauffee = null
        THEN: 200 OK, surface_chauffee = None (suppression)
        """
        batiment = await self._make_batiment(integration_db_session, new_user)
        # First set surface_chauffee
        await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 150},
        )

        # Then clear it
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": None},
        )
        assert response.status_code == 200
        assert response.json()["surfaceChauffee"] is None

    async def test_patch_surface_plancher_makes_chauffee_invalid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: surface_plancher = 200, surface_chauffee = 190
        WHEN: PATCH surface_plancher = 150 (< surface_chauffee existante)
        THEN: 422 naming ``surfacePlancher``, the field to correct
        """
        batiment = await self._make_batiment(integration_db_session, new_user)
        # First set surface_chauffee
        await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 190},
        )

        # Then reduce surface_plancher
        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 150},
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SurfacePlancherValidationError"
        assert "inférieure à la surface chauffée" in body["message"]
        assert body["detail"][0]["type"] == (
            "value_error.surface_plancher_lt_surface_chauffee"
        )
        assert body["detail"][0]["loc"] == ["body", "surfacePlancher"]

    async def test_patch_surface_chauffee_zero_accepted(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200
        WHEN: PATCH surface_chauffee = 0
        THEN: 200 OK, surface_chauffee = 0 (0 = aucune surface chauffée)
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 0},
        )
        assert response.status_code == 200
        assert response.json()["surfaceChauffee"] == 0

    async def test_patch_both_surfaces_valid(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200
        WHEN: PATCH surface_plancher = 300, surface_chauffee = 250
        THEN: 200 OK, both updated
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 300, "surfaceChauffee": 250},
        )
        assert response.status_code == 200
        assert response.json()["surfacePlancher"] == 300
        assert response.json()["surfaceChauffee"] == 250

    async def test_patch_both_surfaces_chauffee_gt_plancher_rejected(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment
        WHEN: PATCH surface_plancher = 200, surface_chauffee = 300
        THEN: 422 (validé par le schéma Pydantic avant même le service)
        """
        batiment = await self._make_batiment(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 200, "surfaceChauffee": 300},
        )
        assert response.status_code == 422

    async def test_get_batiment_includes_surface_chauffee(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_chauffee = 150
        WHEN: GET /batiments?siteId={id}
        THEN: surfaceChauffee = 150 dans la réponse
        """
        batiment = await self._make_batiment(integration_db_session, new_user)
        await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 150},
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={batiment.site_id}")
        )
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["surfaceChauffee"] == 150
        assert items[0]["surfacePlancher"] == 200


class TestUpdateBatimentSourceSurfacePlancher:
    """Tests d'intégration pour la source de la surface plancher lors d'un PATCH."""

    async def _make_batiment(self, db, user, **batiment_kwargs):
        op = await OrganismePublicFactory.create(
            session=db, nom="Test OP Source Surface"
        )
        _ = await UserRoleFactory.create(
            session=db,
            organisme_public=op,
            user=user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=db, op=op, nom="Site Source Surface")
        return await BatimentFactory.create(
            session=db,
            site=site,
            nom="Bâtiment Test Source",
            **batiment_kwargs,
        )

    async def test_patch_surface_plancher_sets_source_utilisateur(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200 et source = urbs
        WHEN: PATCH surface_plancher = 456
        THEN: 200 OK, source_surface_plancher passe à utilisateur
        """
        batiment = await self._make_batiment(
            integration_db_session,
            new_user,
            surface_plancher=200.0,
            source_surface_plancher=SourceDonneeEnum.urbs.value,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 456},
        )

        assert response.status_code == 200
        await integration_db_session.refresh(batiment)
        assert batiment.surface_plancher == 456
        assert batiment.source_surface_plancher == SourceDonneeEnum.utilisateur.value

    async def test_patch_adding_surface_plancher_sets_source_utilisateur(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment sans surface_plancher et source = urbs
        WHEN: PATCH surface_plancher = 111
        THEN: 200 OK, source_surface_plancher passe à utilisateur
        """
        batiment = await self._make_batiment(
            integration_db_session,
            new_user,
            surface_plancher=None,
            source_surface_plancher=SourceDonneeEnum.urbs.value,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 111},
        )

        assert response.status_code == 200
        await integration_db_session.refresh(batiment)
        assert batiment.surface_plancher == 111
        assert batiment.source_surface_plancher == SourceDonneeEnum.utilisateur.value

    async def test_patch_clearing_surface_plancher_clears_source(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200 et source = urbs
        WHEN: PATCH surface_plancher = null
        THEN: 200 OK, la surface est effacée et la source aussi, car une
              source ne doit pas décrire une valeur qui n'existe plus
        """
        batiment = await self._make_batiment(
            integration_db_session,
            new_user,
            surface_plancher=200.0,
            surface_chauffee=None,
            source_surface_plancher=SourceDonneeEnum.urbs.value,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": None},
        )

        assert response.status_code == 200
        await integration_db_session.refresh(batiment)
        assert batiment.surface_plancher is None
        assert batiment.source_surface_plancher is None

    async def test_patch_same_surface_plancher_keeps_source(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200 et source = urbs
        WHEN: PATCH surface_plancher = 200 (valeur inchangée)
        THEN: 200 OK, source_surface_plancher reste urbs
        """
        batiment = await self._make_batiment(
            integration_db_session,
            new_user,
            surface_plancher=200.0,
            source_surface_plancher=SourceDonneeEnum.urbs.value,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfacePlancher": 200},
        )

        assert response.status_code == 200
        await integration_db_session.refresh(batiment)
        assert batiment.source_surface_plancher == SourceDonneeEnum.urbs.value

    async def test_patch_other_field_keeps_source(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un bâtiment avec surface_plancher = 200 et source = urbs
        WHEN: PATCH est_chauffe_refroidi = False (surface non touchée)
        THEN: 200 OK, source_surface_plancher reste urbs
        """
        batiment = await self._make_batiment(
            integration_db_session,
            new_user,
            surface_plancher=200.0,
            source_surface_plancher=SourceDonneeEnum.urbs.value,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"estChauffeRefroidi": False},
        )

        assert response.status_code == 200
        await integration_db_session.refresh(batiment)
        assert batiment.source_surface_plancher == SourceDonneeEnum.urbs.value


async def _distribution_rows(session, pdl_id):
    """(site_id, batiment_id, percentage) of every row of a PDL."""
    rows = (
        (
            await session.execute(
                select(DistributionPDL).where(DistributionPDL.pdl_id == pdl_id)
            )
        )
        .scalars()
        .all()
    )
    return {(r.site_id, r.batiment_id, r.percentage) for r in rows}


async def _count(session, model, pdl_id):
    return await session.scalar(
        select(func.count()).select_from(model).where(model.pdl_id == pdl_id)
    )


async def _exists(session, model, entity_id):
    return (
        await session.execute(select(exists(model).where(model.id == entity_id)))
    ).scalar()


async def _op_with_editor(session, new_user, nom="OP Delete Batiment"):
    op = await OrganismePublicFactory.create(session=session, nom=nom)
    _ = await UserRoleFactory.create(
        session=session, organisme_public=op, user=new_user, role=RoleEnum.editor
    )
    return op


class TestDeleteBatimentPdlDissociation:
    """DELETE /batiments/{id}: explicit, audited PDL dissociation (IS-1846)."""

    async def test_case1_mono_site_only_batiment_row_removed(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a mono-site PDL split 40/60 on B1/B2 (batiments mode)
        WHEN B1 is deleted
        THEN only B1's row is removed, B2 keeps 60 %, the PDL is dissociated
        but not orphan and its consommations are untouched."""
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=40
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b2, percentage=60
        )
        for mois in (1, 2):
            await ConsommationPDLFactory.create(
                session=integration_db_session, pdl=pdl, annee=2025, mois=mois
            )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}")
        )

        assert response.status_code == 200, response.content
        assert response.json() == {
            "pdlsSupprimes": [],
            "pdlsDissocies": [str(pdl.id)],
            "pdlsBasculesModeSite": [],
            "pdlsOrphelins": [],
        }
        assert await _distribution_rows(integration_db_session, pdl.id) == {
            (site.id, b2.id, 60)
        }
        assert await _count(integration_db_session, ConsommationPDL, pdl.id) == 2
        assert await _exists(integration_db_session, Batiment, b1.id) is False

    async def test_case1_orphan_pdl_kept_with_consommations(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a PDL whose only row is on the deleted batiment
        WHEN the batiment is deleted without deletePdlIds
        THEN the PDL becomes orphan: still present, no row, consommations kept."""
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=100
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=1
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}")
        )

        assert response.status_code == 200, response.content
        assert response.json() == {
            "pdlsSupprimes": [],
            "pdlsDissocies": [str(pdl.id)],
            "pdlsBasculesModeSite": [],
            "pdlsOrphelins": [str(pdl.id)],
        }
        assert await _exists(integration_db_session, PDL, pdl.id) is True
        assert await _distribution_rows(integration_db_session, pdl.id) == set()
        assert await _count(integration_db_session, ConsommationPDL, pdl.id) == 1

    async def test_case2_sites_mode_pdl_untouched(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a sites-mode PDL on the batiment's site
        WHEN a batiment of that site is deleted
        THEN the PDL rows are unchanged and it is absent from the response."""
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        other_site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=70
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=other_site, percentage=30
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}")
        )

        assert response.status_code == 200, response.content
        assert response.json() == {
            "pdlsSupprimes": [],
            "pdlsDissocies": [],
            "pdlsBasculesModeSite": [],
            "pdlsOrphelins": [],
        }
        assert await _distribution_rows(integration_db_session, pdl.id) == {
            (site.id, None, 70),
            (other_site.id, None, 30),
        }

    async def test_case3_multi_site_switches_to_sites_mode(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a PDL at 40 % B1 (site A), 30 % B2 (site A), 30 % B3 (site B)
        WHEN B1 is deleted
        THEN the PDL is switched to sites mode: A = 70 %, B = 30 %, total
        unchanged, no batiment row left, consommations untouched."""
        op = await _op_with_editor(integration_db_session, new_user)
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        for bat, pct in ((b1, 40), (b2, 30), (b3, 30)):
            await DistributionPDLBatimentsFactory.create(
                session=integration_db_session, pdl=pdl, batiment=bat, percentage=pct
            )
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=1
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}")
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["pdlsSupprimes"] == []
        assert body["pdlsDissocies"] == []
        assert body["pdlsOrphelins"] == []
        assert len(body["pdlsBasculesModeSite"]) == 1
        bascule = body["pdlsBasculesModeSite"][0]
        assert bascule["id"] == str(pdl.id)
        assert {(d["siteId"], d["percentage"]) for d in bascule["distribution"]} == {
            (str(site_a.id), 70),
            (str(site_b.id), 30),
        }
        assert await _distribution_rows(integration_db_session, pdl.id) == {
            (site_a.id, None, 70),
            (site_b.id, None, 30),
        }
        assert await _count(integration_db_session, ConsommationPDL, pdl.id) == 1
        assert await _exists(integration_db_session, Batiment, b1.id) is False

    async def test_delete_pdl_ids_deletes_pdl_attached_only_to_batiment(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=100
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl, annee=2025, mois=1
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )

        assert response.status_code == 200, response.content
        assert response.json() == {
            "pdlsSupprimes": [str(pdl.id)],
            "pdlsDissocies": [],
            "pdlsBasculesModeSite": [],
            "pdlsOrphelins": [],
        }
        assert await _exists(integration_db_session, PDL, pdl.id) is False
        assert await _count(integration_db_session, ConsommationPDL, pdl.id) == 0
        assert await _exists(integration_db_session, Batiment, b1.id) is False

    async def test_delete_pdl_ids_conflict_multi_batiments(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """A PDL also attached to another batiment of the same site cannot be
        deleted with the batiment: 409 and nothing is changed."""
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=50
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b2, percentage=50
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )

        assert response.status_code == 409, response.content
        assert response.json()["name"] == "BatimentDeletionPDLConflictError"
        assert await _exists(integration_db_session, Batiment, b1.id) is True
        assert await _distribution_rows(integration_db_session, pdl.id) == {
            (site.id, b1.id, 50),
            (site.id, b2.id, 50),
        }

    async def test_delete_pdl_ids_conflict_multi_site(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_editor(integration_db_session, new_user)
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=60
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b3, percentage=40
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )

        assert response.status_code == 409, response.content
        assert await _exists(integration_db_session, Batiment, b1.id) is True
        assert await _distribution_rows(integration_db_session, pdl.id) == {
            (site_a.id, b1.id, 60),
            (site_b.id, b3.id, 40),
        }

    async def test_delete_pdl_ids_not_attached_is_ignored(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """A deletePdlIds entry not attached to the batiment is ignored (same
        contract as DELETE /sites): the PDL survives."""
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )

        assert response.status_code == 200, response.content
        assert response.json()["pdlsSupprimes"] == []
        assert await _exists(integration_db_session, PDL, pdl.id) is True

    async def test_no_consommation_deleted_outside_delete_pdl_ids(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Invariant: consommation_pdl rows are only ever deleted through
        deletePdlIds (case 1, case 3 and sites-mode PDLs keep theirs)."""
        op = await _op_with_editor(integration_db_session, new_user)
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl_case1 = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op
        )
        pdl_case3 = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op
        )
        pdl_sites = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op
        )
        pdl_deleted = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_case1, batiment=b1, percentage=100
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_case3, batiment=b1, percentage=50
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_case3, batiment=b3, percentage=50
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_sites, site=site_a, percentage=100
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_deleted, batiment=b1, percentage=100
        )
        for pdl in (pdl_case1, pdl_case3, pdl_sites, pdl_deleted):
            for mois in (1, 2, 3):
                await ConsommationPDLFactory.create(
                    session=integration_db_session, pdl=pdl, annee=2025, mois=mois
                )

        response = await authenticated_async_client.delete(
            build_api_url(f"batiments/{b1.id!s}"),
            params={"deletePdlIds": [str(pdl_deleted.id)]},
        )

        assert response.status_code == 200, response.content
        for pdl in (pdl_case1, pdl_case3, pdl_sites):
            assert await _count(integration_db_session, ConsommationPDL, pdl.id) == 3
        assert (
            await _count(integration_db_session, ConsommationPDL, pdl_deleted.id) == 0
        )


class TestBatimentImpact:
    """GET /batiments/{id}/impact"""

    async def test_impact_lists_attached_pdls_with_effect(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_editor(integration_db_session, new_user)
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl_orphan = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="11111111111111"
        )
        pdl_case1 = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="22222222222222"
        )
        pdl_case3 = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="33333333333333"
        )
        pdl_sites = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="44444444444444"
        )
        pdl_other_bat = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="55555555555555"
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_orphan, batiment=b1, percentage=100
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_case1, batiment=b1, percentage=40
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_case1, batiment=b2, percentage=60
        )
        for bat, pct in ((b1, 40), (b2, 30), (b3, 30)):
            await DistributionPDLBatimentsFactory.create(
                session=integration_db_session,
                pdl=pdl_case3,
                batiment=bat,
                percentage=pct,
            )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_sites, site=site_a, percentage=100
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl_other_bat,
            batiment=b2,
            percentage=100,
        )
        rows_before = await integration_db_session.scalar(
            select(func.count()).select_from(DistributionPDL)
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments/{b1.id!s}/impact")
        )

        assert response.status_code == 200, response.content
        pdls = {p["pdlIdentifier"]: p for p in response.json()["pdls"]}
        assert set(pdls) == {"11111111111111", "22222222222222", "33333333333333"}
        assert pdls["11111111111111"] == {
            "id": str(pdl_orphan.id),
            "pdlIdentifier": "11111111111111",
            "typeEnergie": "electricite",
            "percentage": 100,
            "multiSite": False,
            "mode": "batiments",
            "effet": "ligne_supprimee",
            "devientOrphelin": True,
        }
        assert pdls["22222222222222"] == {
            "id": str(pdl_case1.id),
            "pdlIdentifier": "22222222222222",
            "typeEnergie": "electricite",
            "percentage": 40,
            "multiSite": False,
            "mode": "batiments",
            "effet": "ligne_supprimee",
            "devientOrphelin": False,
        }
        assert pdls["33333333333333"] == {
            "id": str(pdl_case3.id),
            "pdlIdentifier": "33333333333333",
            "typeEnergie": "electricite",
            "percentage": 40,
            "multiSite": True,
            "mode": "batiments",
            "effet": "bascule_mode_site",
            "devientOrphelin": False,
        }
        # Read-only endpoint: nothing changed
        rows_after = await integration_db_session.scalar(
            select(func.count()).select_from(DistributionPDL)
        )
        assert rows_after == rows_before

    async def test_impact_without_pdl_returns_empty_list(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_editor(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)

        response = await authenticated_async_client.get(
            build_api_url(f"batiments/{b1.id!s}/impact")
        )

        assert response.status_code == 200, response.content
        assert response.json() == {"pdls": []}

    async def test_impact_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP no role"
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)

        response = await authenticated_async_client.get(
            build_api_url(f"batiments/{b1.id!s}/impact")
        )

        assert response.status_code == 404


class TestUpdateBatimentVerificationReset:
    """PATCH /batiments/{id}: an effective change of the emprise or of the
    RNB set resets the site verification (IS-1847)."""

    async def _verified_site_and_batiment(self, session, new_user):
        op = await _op_with_editor(session, new_user, nom="OP Verif Reset")
        site = await SiteFactory.create(session=session, op=op, est_verifie=True)
        await SiteParcelleFactory.create(
            session=session, site=site, reference_cadastrale="P"
        )
        batiment = await BatimentFactory.create(session=session, site=site)
        await BatimentRNBFactory.create(
            session=session, batiment=batiment, rnb_id="RNB-1"
        )
        await recompute_site_computed_fields(session, site.id)
        await session.commit()
        await session.refresh(site)
        assert site.est_verifie is True
        return site, batiment

    async def test_new_rnbs_reset_site_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        site, batiment = await self._verified_site_and_batiment(
            integration_db_session, new_user
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={
                "emprise": {
                    "type": "MultiPolygon",
                    "coordinates": [[[[2, 48], [3, 48], [3, 49], [2, 49], [2, 48]]]],
                },
                "rnbs": ["RNB-2", "RNB-2"],
            },
        )

        assert response.status_code == 200, response.content
        assert {r["rnbId"] for r in response.json()["rnbs"]} == {"RNB-2"}
        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_same_rnbs_and_emprise_keep_site_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        site, batiment = await self._verified_site_and_batiment(
            integration_db_session, new_user
        )
        (current,) = (
            await authenticated_async_client.get(
                build_api_url("batiments"), params={"siteId": str(site.id)}
            )
        ).json()["items"]

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"nom": "Renommé", "emprise": current["emprise"], "rnbs": ["RNB-1"]},
        )

        assert response.status_code == 200, response.content
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_clearing_rnbs_is_refused_and_keeps_site_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """The RNB set is replaced, never emptied: ``null`` is refused, so the
        site verification is untouched and the building keeps its RNB."""
        site, batiment = await self._verified_site_and_batiment(
            integration_db_session, new_user
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"), json={"rnbs": None}
        )

        assert response.status_code == 422, response.content
        assert response.json()["detail"][0]["loc"] == ["body", "rnbs"]
        await integration_db_session.refresh(site)
        assert site.est_verifie is True


class TestBatimentRaisonSociale:
    """Raison sociale propriétaire / occupant, dérivée des SIREN (IS-1963).

    La valeur est lue depuis ``organisme_public.nom`` : les tests créent les
    organismes référencés par les SIREN du bâtiment, et vérifient qu'aucun appel
    au référentiel externe n'est fait à la lecture.
    """

    async def _site_with_editor(self, session, new_user):
        op = await OrganismePublicFactory.create(
            session=session, nom="Test OP for Batiments"
        )
        _ = await UserRoleFactory.create(
            session=session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=session, op=op, nom="Site de Test")
        return site

    async def test_get_batiments_unknown_siren_is_null_without_external_lookup(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
        mock_lookup_siren_external,
    ):
        """
        GIVEN a batiment whose SIREN is unknown to the OP referential
        WHEN GET /batiments
        THEN raisonSociale* is null and no external SIREN lookup is performed
        """
        site = await self._site_with_editor(integration_db_session, new_user)
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            siren_proprietaire="999999998",
            siren_occupant="999999998",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"batiments?siteId={site.id!s}")
        )

        assert response.status_code == 200
        (item,) = response.json()["items"]
        assert item["sirenProprietaire"] == "999999998"
        assert item["raisonSocialeProprietaire"] is None
        assert item["raisonSocialeOccupant"] is None
        mock_lookup_siren_external.assert_not_called()

    async def test_patch_siren_change_recomputes_raison_sociale(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment whose occupant SIREN resolves to an OP
        WHEN PATCH changes that SIREN to another OP
        THEN the response carries the NEW raison sociale, never the previous one
        """
        site = await self._site_with_editor(integration_db_session, new_user)
        await OrganismePublicFactory.create(
            session=integration_db_session, id="111111111", nom="Ancienne Commune"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, id="222222222", nom="Nouvelle Commune"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            siren_proprietaire="111111111",
            siren_occupant="111111111",
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"sirenOccupant": "222222222"},
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["sirenOccupant"] == "222222222"
        assert body["raisonSocialeOccupant"] == "Nouvelle Commune"
        assert body["raisonSocialeProprietaire"] == "Ancienne Commune"

    async def test_patch_externally_known_siren_has_no_raison_sociale(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
        mock_lookup_siren_external,
    ):
        """
        GIVEN a SIREN accepted by the write path through the external referential
              (no organisme_public row)
        WHEN PATCH sets it on a batiment
        THEN the write succeeds and raisonSociale* stays null

        Contrat assumé : la résolution des SIREN connus uniquement du référentiel
        externe est différée à un ticket ultérieur ; aucun appel externe n'est
        fait à la lecture.
        """
        site = await self._site_with_editor(integration_db_session, new_user)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"sirenOccupant": "999999998"},
        )

        assert response.status_code == 200, response.content
        mock_lookup_siren_external.assert_called()
        body = response.json()
        assert body["sirenOccupant"] == "999999998"
        assert body["raisonSocialeOccupant"] is None

    async def test_patch_clearing_siren_nulls_raison_sociale(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a batiment with a resolvable occupant SIREN
        WHEN PATCH clears it
        THEN raisonSocialeOccupant is null in the response
        """
        site = await self._site_with_editor(integration_db_session, new_user)
        await OrganismePublicFactory.create(
            session=integration_db_session, id="222222222", nom="Nouvelle Commune"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            siren_proprietaire="222222222",
            siren_occupant="222222222",
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id!s}"),
            json={"sirenOccupant": None},
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["sirenOccupant"] is None
        assert body["raisonSocialeOccupant"] is None
        assert body["raisonSocialeProprietaire"] == "Nouvelle Commune"
