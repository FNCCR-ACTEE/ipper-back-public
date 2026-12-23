from unittest.mock import AsyncMock, patch
from uuid import uuid4

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape, to_shape
import pytest
from shapely import MultiPolygon, Polygon
from shapely.geometry import shape as shapely_shape
from sqlalchemy import exists, func, select, text

from app.constants.geo import SRID_WGS_84
from app.core.constants import SITE_BATCH_DELETE_MAX_SITES
from app.enums.role import RoleEnum
from app.exceptions.referentiel import ReferentielUnavailableError
from app.models import Adresse, Batiment
from app.models.batiment import BatimentRNB
from app.models.consommation_pdl import ConsommationPDL
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site, SiteParcelle
from app.services.referentiel import ParcelleEmprisesResult
import app.services.site as site_service
from app.services.site import (
    recompute_site_computed_fields,
    recompute_total_site_surface,
)
from app.services.site_climat_job import site_climat_lock

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLFactory
from tests.factory.referentiel import PARCELLE_KEY, create_referentiel_sample
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.station_meteo import StationMeteoFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url
from tests.utils.sql import (
    is_write_statement,
    record_sql_statements,
    selects_column,
)


# Simple square emprise returned by the default parcelle referentiel stub.
DEFAULT_PARCELLE_EMPRISE_WKB = from_shape(
    MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)])]),
    srid=SRID_WGS_84,
)


def _multi_polygon_wkb(geojson: dict) -> WKBElement:
    """Convert a GeoJSON MultiPolygon dict into a SRID-4326 WKBElement."""
    wkb = from_shape(shapely_shape(geojson), srid=SRID_WGS_84)
    assert isinstance(wkb, WKBElement)
    return wkb


def _fake_adresse_api_data(cle_interop_bans) -> dict[str, dict]:
    """Minimal referentiel adresse API payload for the given BAN keys."""
    return {
        key: {
            "cle_interop_ban": key,
            "numero": 3,
            "rep": None,
            "nom_voie": "Rue de l'Ordre",
            "code_postal": "94120",
            "code_insee": "94033",
            "nom_commune": "Fontenay-sous-Bois",
            "position": {"type": "Point", "coordinates": [2.4697, 48.8566]},
        }
        for key in cle_interop_bans
    }


@pytest.fixture(autouse=True)
def mock_parcelle_referentiel():
    """Keep integration tests offline by stubbing the parcelle referentiel.

    By default, every requested reference resolves to the same square emprise,
    so site create/update flows can compute a geometry without network access.
    Tests needing another behaviour (unknown refs, missing geometry, API
    failure) override it with their own ``patch`` context.
    """

    async def fake_fetch(references, *, session=None):
        refs = list(dict.fromkeys(references))
        return ParcelleEmprisesResult(
            emprises={ref: DEFAULT_PARCELLE_EMPRISE_WKB for ref in refs},
            known_refs=set(refs),
            failed_refs=set(),
        )

    with patch(
        "app.services.referentiel.fetch_parcelles_emprises_batch",
        side_effect=fake_fetch,
    ) as mock:
        yield mock


class TestListSites:
    async def test_get_sites(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 001"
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
            nom="Test Site 001",
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="9999999999"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Test Batiment 001",
            surface_plancher=100.0,
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL123456",
            unit="kwh",
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl,
            batiment=batiment,
            percentage=100,
        )
        await recompute_site_computed_fields(integration_db_session, site.id)
        await integration_db_session.commit()

        op2 = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 002"
        )
        _ = await SiteFactory.create(
            session=integration_db_session,
            op=op2,
            nom="Test Site 002",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}")
        )
        assert response.status_code == 200

        expected_response = {
            "items": [
                {
                    "id": str(site.id),
                    "opId": str(op.id),
                    "nom": "Test Site 001",
                    "estVerifie": False,
                    "estIncomplet": True,
                    "surfaceTotale": 100.0,
                    "surfacesManquantes": 0,
                    "niveauHpe": "non_renseigne",
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [0, 0],
                                    [1, 0],
                                    [1, 1],
                                    [0, 1],
                                    [0, 0],
                                ]
                            ]
                        ],
                    },
                    "parcelles": [
                        {
                            "referenceCadastrale": "9999999999",
                        }
                    ],
                    "usagePrincipal": "administratif",
                    "adressePrincipale": {
                        "cleInteropBan": site.adresse_principale.cle_interop_ban,
                        "codeInsee": "75056",
                        "codePostal": "75001",
                        "nomCommune": "Paris",
                        "nomVoie": site.adresse_principale.nom_voie,
                        "numero": int(site.adresse_principale.numero),
                        "rep": None,
                        "nomLieuDit": None,
                        "position": {
                            "type": "Point",
                            "coordinates": [2.4255611, 48.8481729],
                        },
                    },
                    "adresseImport": None,
                    "adresseManuelle": None,
                    "parcellesImport": None,
                    "estNonLocalise": False,
                    "motifAjustement": None,
                    "pdls": [
                        {"id": str(pdl.id), "pdlIdentifier": "PDL123456"},
                    ],
                }
            ],
            "total": 1,
        }

        assert response.json() == expected_response

    async def test_get_sites_include_emprises_false_omits_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a localized site
        WHEN GET /sites?opId=...&includeEmprises=false
        THEN the item is returned without an emprise key
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP No Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site No Emprise"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}&includeEmprises=false")
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert "emprise" not in body["items"][0]

    async def test_get_sites_default_keeps_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a localized site
        WHEN GET /sites?opId=... without includeEmprises (default true)
        THEN the item keeps its emprise (backward-compatible)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP With Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site With Emprise"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}")
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["emprise"] is not None
        assert item["emprise"]["type"] == "MultiPolygon"

    async def test_get_sites_include_emprises_toggles_the_selected_columns(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """
        GIVEN an OP with a localized site
        WHEN GET /sites?opId=... is called with and without includeEmprises=false
        THEN only the default call selects the emprise column
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Defer Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site Defer Emprise"
        )

        with record_sql_statements(integration_engine) as without_emprise:
            response = await authenticated_async_client.get(
                build_api_url(f"sites?opId={op.id!s}&includeEmprises=false")
            )
        assert response.status_code == 200

        with record_sql_statements(integration_engine) as with_emprise:
            response = await authenticated_async_client.get(
                build_api_url(f"sites?opId={op.id!s}")
            )
        assert response.status_code == 200

        # The qualified name targets the site column: the authorization
        # dependency loads other tables (OP, user roles) that carry their own
        # emprise.
        assert not selects_column(without_emprise, "site.emprise")
        assert selects_column(with_emprise, "site.emprise")

    async def test_get_sites_carry_the_cached_reason_without_a_query_per_site(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """GIVEN an OP with one site and another with five, each site with its
        cached climatic reason
        WHEN both lists are read
        THEN every item carries motifAjustement and the second list runs no more
        SELECT statements than the first."""
        motifs = [
            "site_non_localise",
            None,
            "usage_sans_categorie",
            "site_sans_surface_chauffee",
            None,
        ]
        ops = []
        for nombre in (1, 5):
            op = await OrganismePublicFactory.create(session=integration_db_session)
            await UserRoleFactory.create(
                session=integration_db_session,
                organisme_public=op,
                user=new_user,
                role=RoleEnum.editor,
            )
            for index in range(nombre):
                await SiteFactory.create(
                    session=integration_db_session,
                    op=op,
                    nom=f"Site {index}",
                    motif_ajustement=motifs[index],
                )
            ops.append(op)
        await integration_db_session.commit()
        integration_db_session.expunge_all()

        with record_sql_statements(integration_engine) as un_site:
            petite = await authenticated_async_client.get(
                build_api_url(f"sites?opId={ops[0].id!s}")
            )
        with record_sql_statements(integration_engine) as cinq_sites:
            grande = await authenticated_async_client.get(
                build_api_url(f"sites?opId={ops[1].id!s}")
            )

        assert (petite.status_code, grande.status_code) == (200, 200)
        assert [s["motifAjustement"] for s in grande.json()["items"]] == motifs
        selects = [s for s in cinq_sites if s.lstrip().upper().startswith("SELECT")]
        assert len(selects) == len(
            [s for s in un_site if s.lstrip().upper().startswith("SELECT")]
        )

    async def test_get_sites_filter_on_the_cached_reason(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an OP with two unlocated sites and one adjusted site
        WHEN the list is filtered on motifAjustement
        THEN only the matching sites come back and total follows the filter."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        for nom, motif in (
            ("Annexe", "site_non_localise"),
            ("Mairie", None),
            ("Préau", "site_non_localise"),
        ):
            await SiteFactory.create(
                session=integration_db_session, op=op, nom=nom, motif_ajustement=motif
            )
        await integration_db_session.commit()

        non_localises = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}&motifAjustement=site_non_localise")
        )
        aucun = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}&motifAjustement=usage_sans_categorie")
        )
        inconnu = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}&motifAjustement=pas_un_motif")
        )

        assert non_localises.status_code == 200
        assert [s["nom"] for s in non_localises.json()["items"]] == ["Annexe", "Préau"]
        assert non_localises.json()["total"] == 2
        assert (aucun.json()["items"], aucun.json()["total"]) == ([], 0)
        assert inconnu.status_code == 422

    async def test_get_sites_include_emprises_false_from_a_fresh_session(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a localized site unknown to the session identity map
        WHEN GET /sites?opId=...&includeEmprises=false
        THEN the item is served without touching the deferred emprise column
        (production path: nothing is preloaded, so a lazy load would raise)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Fresh Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site Fresh Emprise"
        )
        op_id = str(op.id)
        integration_db_session.expunge_all()

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op_id}&includeEmprises=false")
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["nom"] == "Test Site Fresh Emprise"
        assert "emprise" not in item

    async def test_get_sites_without_batiments_omits_batiments_key(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a site and a bâtiment
        WHEN GET /sites?opId=... without withBatiments (default false)
        THEN the site item has no batiments key (backward-compatible)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP No Batiments"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site No Batiments"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment No Batiments"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}")
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert "batiments" not in item

    async def test_get_sites_with_batiments_embeds_batiments_with_emprises(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a site and a bâtiment
        WHEN GET /sites?opId=...&withBatiments=true (default emprises)
        THEN the site item embeds its bâtiments, each keeping its emprise
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP With Batiments"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site With Batiments"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Bâtiment With Batiments"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}&withBatiments=true")
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["emprise"] is not None
        assert len(item["batiments"]) == 1
        assert item["batiments"][0]["nom"] == "Bâtiment With Batiments"
        assert item["batiments"][0]["emprise"] is not None
        assert item["batiments"][0]["emprise"]["type"] == "MultiPolygon"

    async def test_get_sites_with_batiments_include_emprises_false_omits_all_emprises(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a site and a bâtiment
        WHEN GET /sites?opId=...&withBatiments=true&includeEmprises=false (IS-2007)
        THEN the site item embeds its bâtiments, and neither the site nor its
             bâtiments carry an emprise key
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Batiments No Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Test Site Batiments No Emprise"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment No Emprise",
        )

        response = await authenticated_async_client.get(
            build_api_url(
                f"sites?opId={op.id!s}&withBatiments=true&includeEmprises=false"
            )
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert "emprise" not in item
        assert len(item["batiments"]) == 1
        assert item["batiments"][0]["nom"] == "Bâtiment No Emprise"
        assert "emprise" not in item["batiments"][0]

    async def test_get_sites_with_batiments_include_emprises_toggles_the_selected_columns(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """
        GIVEN an OP with a site and a bâtiment
        WHEN GET /sites?opId=...&withBatiments=true is called with and without
             includeEmprises=false
        THEN only the default call selects the batiment emprise column
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Defer Batiment Emprise"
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
            nom="Test Site Defer Batiment Emprise",
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Defer Emprise",
        )

        with record_sql_statements(integration_engine) as without_emprise:
            response = await authenticated_async_client.get(
                build_api_url(
                    f"sites?opId={op.id!s}&withBatiments=true&includeEmprises=false"
                )
            )
        assert response.status_code == 200

        with record_sql_statements(integration_engine) as with_emprise:
            response = await authenticated_async_client.get(
                build_api_url(f"sites?opId={op.id!s}&withBatiments=true")
            )
        assert response.status_code == 200

        # Qualified names: the same request also selects site.emprise, so the
        # bare "emprise" would match either table.
        assert not selects_column(without_emprise, "batiment.emprise")
        assert selects_column(with_emprise, "batiment.emprise")
        # The site emprise follows the same toggle.
        assert not selects_column(without_emprise, "site.emprise")
        assert selects_column(with_emprise, "site.emprise")

    async def test_get_sites_with_batiments_include_emprises_false_from_a_fresh_session(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN an OP with a site and a bâtiment unknown to the session identity map
        WHEN GET /sites?opId=...&withBatiments=true&includeEmprises=false
        THEN the batiments are served without touching the deferred emprise
        columns (production path: nothing is preloaded, so a lazy load would
        raise)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Fresh Batiment Emprise"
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
            nom="Test Site Fresh Batiment Emprise",
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment Fresh Emprise",
        )
        op_id = str(op.id)
        integration_db_session.expunge_all()

        response = await authenticated_async_client.get(
            build_api_url(
                f"sites?opId={op_id}&withBatiments=true&includeEmprises=false"
            )
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["nom"] == "Test Site Fresh Batiment Emprise"
        assert "emprise" not in item
        assert [bat["nom"] for bat in item["batiments"]] == ["Bâtiment Fresh Emprise"]
        assert "emprise" not in item["batiments"][0]


class TestSiteMultiSitePDL:
    """Verify Site.pdls covers all PDL distribution paths."""

    async def test_get_site_includes_multisite_pdl_sites_mode(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP MS Sites"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS A"
        )
        site_b = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS B"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="MS_SITES",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=70
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_b, percentage=30
        )
        await integration_db_session.commit()

        for site in (site_a, site_b):
            response = await authenticated_async_client.get(
                build_api_url(f"sites/{site.id!s}")
            )
            assert response.status_code == 200
            assert response.json()["pdls"] == [
                {"id": str(pdl.id), "pdlIdentifier": "MS_SITES"},
            ]

    async def test_get_site_includes_multisite_pdl_batiments_mode(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # Multi-site batiments mode: 2 batiments on 2 distinct sites of the
        # same OP. Each site sees the PDL via its own batiment.
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP MS Bat"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS Bat A"
        )
        site_b = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS Bat B"
        )
        bat_a = await BatimentFactory.create(
            session=integration_db_session, site=site_a, nom="Bat A"
        )
        bat_b = await BatimentFactory.create(
            session=integration_db_session, site=site_b, nom="Bat B"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="MS_BAT",
            unit="kwh",
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_a, percentage=60
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_b, percentage=40
        )
        await integration_db_session.commit()

        for site in (site_a, site_b):
            response = await authenticated_async_client.get(
                build_api_url(f"sites/{site.id!s}")
            )
            assert response.status_code == 200
            assert response.json()["pdls"] == [
                {"id": str(pdl.id), "pdlIdentifier": "MS_BAT"},
            ]


class TestGetSite:
    async def test_get_site(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 001"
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
            nom="Test Site 001",
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="9999999999"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Test Batiment 001",
            surface_plancher=100.0,
        )
        # Raison sociale résolue depuis organisme_public.nom (IS-1963) : on crée les
        # organismes référencés par les SIREN du bâtiment.
        for siren in {batiment.siren_proprietaire, batiment.siren_occupant} - {None}:
            await OrganismePublicFactory.create(
                session=integration_db_session, id=siren, nom="Referentiel Test"
            )
        rnb1 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment,
        )
        rnb2 = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment,
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL123456",
            unit="kwh",
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl,
            batiment=batiment,
            percentage=100,
        )
        await recompute_site_computed_fields(integration_db_session, site.id)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}")
        )
        assert response.status_code == 200

        assert response.json() == {
            "id": str(site.id),
            "opId": str(op.id),
            "nom": "Test Site 001",
            "estVerifie": False,
            "estIncomplet": False,
            "surfaceTotale": 100.0,
            "surfacesManquantes": 0,
            "niveauHpe": "non_renseigne",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [0, 0],
                            [1, 0],
                            [1, 1],
                            [0, 1],
                            [0, 0],
                        ]
                    ]
                ],
            },
            "parcelles": [
                {
                    "referenceCadastrale": "9999999999",
                }
            ],
            "usagePrincipal": "administratif",
            "adressePrincipale": {
                "cleInteropBan": site.adresse_principale.cle_interop_ban,
                "codeInsee": "75056",
                "codePostal": "75001",
                "nomCommune": "Paris",
                "nomVoie": site.adresse_principale.nom_voie,
                "numero": int(site.adresse_principale.numero),
                "rep": None,
                "nomLieuDit": None,
                "position": {
                    "type": "Point",
                    "coordinates": [2.4255611, 48.8481729],
                },
            },
            "adresseImport": None,
            "adresseManuelle": None,
            "parcellesImport": None,
            "estNonLocalise": False,
            "motifAjustement": "site_sans_station",
            "batiments": [
                {
                    "id": str(batiment.id),
                    "siteId": str(site.id),
                    "nom": "Test Batiment 001",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": batiment.siren_proprietaire,
                    "sirenOccupant": batiment.siren_occupant,
                    "raisonSocialeProprietaire": "Referentiel Test",
                    "raisonSocialeOccupant": "Referentiel Test",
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
                        "cleInteropBan": batiment.adresse_principale.cle_interop_ban,
                        "codeInsee": "75056",
                        "codePostal": "75001",
                        "nomCommune": "Paris",
                        "nomVoie": batiment.adresse_principale.nom_voie,
                        "numero": int(batiment.adresse_principale.numero),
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
            "pdls": [
                {"id": str(pdl.id), "pdlIdentifier": "PDL123456"},
            ],
            # The factory site has a positioned address but no station: the
            # reason is computed from the loaded site, whatever the cache.
            "ajustementClimatique": {
                "stationMeteoId": None,
                "stationNom": None,
                "statutNormale": None,
                "estStationRemplacee": None,
                "motifAbsence": "site_sans_station",
                "estApproximatif": False,
                "recalculEnCours": False,
            },
        }

    async def test_get_site_says_when_its_climatic_refresh_is_pending(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a located site without station, never recomputed (no cached
        reason), whose refresh_site_climat job is waiting in procrastinate_jobs
        WHEN the site is read
        THEN the ajustementClimatique block says the recompute is pending and
        gives recalcul_en_cours instead of the reason computed from the site,
        then that reason (site_sans_station) once the job is settled."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await integration_db_session.execute(
            text(
                """
                INSERT INTO procrastinate_jobs
                    (queue_name, task_name, lock, queueing_lock, args, status)
                VALUES ('site_climat', 'app.worker.tasks.site_climat.refresh_site_climat',
                        :lock, :lock, :args, 'todo')
                """
            ),
            {
                "lock": site_climat_lock(site.id),
                "args": f'{{"site_id": "{site.id}", "relocate": true}}',
            },
        )
        await integration_db_session.commit()

        pendant = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}")
        )
        await integration_db_session.execute(
            text("UPDATE procrastinate_jobs SET status = 'failed'")
        )
        await integration_db_session.commit()
        apres = await authenticated_async_client.get(build_api_url(f"sites/{site.id}"))

        assert pendant.status_code == 200
        bloc_pendant = pendant.json()["ajustementClimatique"]
        bloc_apres = apres.json()["ajustementClimatique"]
        assert (bloc_pendant["motifAbsence"], bloc_pendant["recalculEnCours"]) == (
            "recalcul_en_cours",
            True,
        )
        assert (bloc_apres["motifAbsence"], bloc_apres["recalculEnCours"]) == (
            "site_sans_station",
            False,
        )
        # The flat field of the detail follows the block, never the cache
        assert pendant.json()["motifAjustement"] == "recalcul_en_cours"
        assert apres.json()["motifAjustement"] == "site_sans_station"

    async def test_get_site_reason_follows_the_last_recompute(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an unlocated school
        WHEN the site is read, then located with a station and read again
        THEN the block first says site_non_localise without a station, then no
        reason with the station and an approximate heated share (no floor
        area): the reason follows the loaded site, not the cached column."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            usage_principal="ecole",
            adresse_principale=None,
            emprise=None,
        )
        site_id = site.id
        await integration_db_session.commit()

        non_localise = await authenticated_async_client.get(
            build_api_url(f"sites/{site_id}")
        )

        station = await StationMeteoFactory.create(
            session=integration_db_session, nom_annexe="Ambérieu"
        )
        site.adresse_principale = await AdresseFactory.create(
            session=integration_db_session
        )
        site.station_meteo_id = station.numero_poste
        numero_poste = station.numero_poste
        await integration_db_session.commit()
        # The app shares the test session: drop the identity map so the second
        # read loads the station instead of the None cached by the first one.
        integration_db_session.expunge_all()

        localise = await authenticated_async_client.get(
            build_api_url(f"sites/{site_id}")
        )

        assert non_localise.status_code == 200
        assert non_localise.json()["ajustementClimatique"] == {
            "stationMeteoId": None,
            "stationNom": None,
            "statutNormale": None,
            "estStationRemplacee": None,
            "motifAbsence": "site_non_localise",
            "estApproximatif": False,
            "recalculEnCours": False,
        }
        assert localise.json()["ajustementClimatique"] == {
            "stationMeteoId": numero_poste,
            "stationNom": "Ambérieu",
            "statutNormale": "complete",
            "estStationRemplacee": False,
            "motifAbsence": None,
            "estApproximatif": True,
            "recalculEnCours": False,
        }

    async def test_get_site_block_is_visible_to_a_reader(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a user who only reads the OP
        WHEN the site is read
        THEN the response carries the ajustementClimatique block."""
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.reader,
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}")
        )

        assert response.status_code == 200
        assert response.json()["ajustementClimatique"]["motifAbsence"] == (
            "site_sans_station"
        )

    async def test_get_site_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test getting a site without permission returns 404."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 001"
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Test Site 001",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}")
        )
        assert response.status_code == 404

    async def test_get_site_not_found(
        self, authenticated_async_client, integration_db_session
    ):
        """Test that get_site endpoint raises 404 for non-existent site ID."""
        # Arrange - Use a random UUID that doesn't exist
        fake_site_id = uuid4()

        # Act - Call the endpoint
        response = await authenticated_async_client.get(
            build_api_url(f"sites/{fake_site_id!s}")
        )

        # Assert - Verify 404 response
        assert response.status_code == 404
        assert response.json() == {
            "message": f"Aucun site trouvé avec l'id {fake_site_id!s}",
            "name": "SiteNotFoundError",
            "status_code": 404,
        }

    async def test_get_site_adresse_exposes_nom_lieu_dit(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site whose BAN address carries a lieu-dit (``nom_ld`` column)
        WHEN reading the site
        THEN the API exposes it as ``nomLieuDit``, never as ``nomLd``
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Lieu-dit"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(
            session=integration_db_session, nom_ld="Les Sablons"
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, adresse_principale=adresse
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}")
        )

        assert response.status_code == 200, response.content
        payload = response.json()["adressePrincipale"]
        assert payload["nomLieuDit"] == "Les Sablons"
        assert "nomLd" not in payload

    async def test_get_site_adresses_exposes_nom_lieu_dit(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site whose batiment carries a BAN address with a lieu-dit
        WHEN listing the site addresses
        THEN each address exposes ``nomLieuDit``, never ``nomLd``
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Adresses"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        adresse = await AdresseFactory.create(
            session=integration_db_session, nom_ld="Les Sablons"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, adresse_principale=adresse
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/adresses")
        )

        assert response.status_code == 200, response.content
        (payload,) = response.json()
        assert payload["cleInteropBan"] == adresse.cle_interop_ban
        assert payload["nomLieuDit"] == "Les Sablons"
        assert "nomLd" not in payload


class TestCreateSite:
    async def test_create_site_with_batiments(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Site Creation"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment_a = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment_b = await AdresseFactory.create(session=integration_db_session)
        # Raison sociale des bâtiments créés, résolue depuis organisme_public.
        await OrganismePublicFactory.create(
            session=integration_db_session, id="237500079", nom="Ile-de-France"
        )

        payload = {
            "opId": str(op.id),
            "nom": "Nouveau Site Test",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            "parcelles": ["TEST_PARCELLE_SITE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [
                {
                    "nom": "Bâtiment A",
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
                    "rnbs": ["RNBA001"],
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": "237500079",
                    "sirenOccupant": "237500079",
                    "estOccupationTotale": True,
                    "surfacePlancher": 500.0,
                    "surfaceChauffee": 200.0,
                    "surfaceRefroidie": 150.0,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": adresse_batiment_a.cle_interop_ban,
                },
                {
                    "nom": "Bâtiment B",
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-1.176299573286626, 45.7599882371272],
                                    [-1.176444131964271, 45.75997476480744],
                                    [-1.176423509201114, 45.75982132982842],
                                    [-1.17627475679635, 45.759830448783486],
                                    [-1.176299573286626, 45.7599882371272],
                                ]
                            ]
                        ],
                    },
                    "rnbs": ["RNBB001"],
                    "usagePrincipal": "administratif",
                    "anneeConstruction": 1985,
                    "sirenProprietaire": "237500079",
                    "sirenOccupant": "237500079",
                    "estOccupationTotale": True,
                    "surfacePlancher": 300.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": adresse_batiment_b.cle_interop_ban,
                },
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()

        # Verify site data
        assert data["nom"] == "Nouveau Site Test"
        assert data["estVerifie"] is False
        assert data["usagePrincipal"] == "ecole"
        assert data["surfaceTotale"] == 800.0  # 500 + 300 auto-computed
        assert data["surfacesManquantes"] == 0
        assert data["adressePrincipale"]["cleInteropBan"] == adresse.cle_interop_ban

        # Verify batiments
        assert len(data["batiments"]) == 2
        batiment_a = next(b for b in data["batiments"] if b["nom"] == "Bâtiment A")
        batiment_b = next(b for b in data["batiments"] if b["nom"] == "Bâtiment B")

        assert batiment_a["usagePrincipal"] == "ecole"
        assert batiment_a["surfacePlancher"] == 500.0
        # Both surfaces are persisted at creation, not only on update
        assert batiment_a["surfaceChauffee"] == 200.0
        assert batiment_a["surfaceRefroidie"] == 150.0
        assert batiment_a["sirenProprietaire"] == "237500079"
        assert batiment_a["sirenOccupant"] == "237500079"
        assert batiment_a["raisonSocialeProprietaire"] == "Ile-de-France"
        assert batiment_a["raisonSocialeOccupant"] == "Ile-de-France"

        assert batiment_b["usagePrincipal"] == "administratif"
        assert batiment_b["surfacePlancher"] == 300.0

        # Verify data persisted in database
        stmt = select(Batiment).where(Batiment.site_id == data["id"])
        result = await integration_db_session.execute(stmt)
        batiments_in_db = result.scalars().all()
        assert len(batiments_in_db) == 2

    async def test_create_site_batiment_without_heated_flag_is_not_filled_in(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site payload whose only building is complete on every field
              but carries no estChauffeRefroidi
        WHEN POST /sites
        THEN the flag is stored and returned as null, the "not filled in"
             default, and the site is incomplete because of it
        """
        # GIVEN
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for heated flag"
        )
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)
        emprise = {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        }
        payload = {
            "opId": str(op.id),
            "nom": "Site sans flag chauffé",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "emprise": emprise,
            "parcelles": ["TEST_PARCELLE_SITE_002"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [
                {
                    "nom": "Bâtiment sans flag",
                    "emprise": emprise,
                    "rnbs": ["RNBC001"],
                    "usagePrincipal": "ecole",
                    "surfacePlancher": 500.0,
                    "adressePrincipale": adresse_batiment.cle_interop_ban,
                }
            ],
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("sites"), json=payload
        )

        # THEN
        assert response.status_code == 201
        data = response.json()
        assert data["batiments"][0]["estChauffeRefroidi"] is None
        assert data["estIncomplet"] is True
        batiment = (
            await integration_db_session.execute(
                select(Batiment).where(Batiment.site_id == data["id"])
            )
        ).scalar_one()
        assert batiment.est_chauffe_refroidi is None

    async def test_create_site_with_batiments_hpe(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site payload with two batiments carrying an hpe object, one
              'atteint' with its date and one 'en_cours' without any detail
        WHEN POST /sites
        THEN each batiment keeps its HPE data and the site aggregates the most
             blocking status
        """
        # GIVEN
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Site HPE"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        emprise = {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        }
        payload = {
            "opId": str(op.id),
            "nom": "Site HPE",
            "usagePrincipal": "administratif",
            "emprise": emprise,
            "parcelles": ["TEST_PARCELLE_SITE_HPE"],
            "batiments": [
                {
                    "nom": "Bâtiment atteint",
                    "emprise": emprise,
                    "rnbs": ["RNBHPE001"],
                    "estOccupationTotale": True,
                    "surfacePlancher": 300.0,
                    "estChauffeRefroidi": True,
                    "hpe": {"niveauHpe": "atteint", "dateAtteinteHpe": "2016-12-30"},
                },
                {
                    "nom": "Bâtiment en cours",
                    "emprise": emprise,
                    "rnbs": ["RNBHPE002"],
                    "estOccupationTotale": True,
                    "surfacePlancher": 200.0,
                    "estChauffeRefroidi": True,
                    "hpe": {"niveauHpe": "en_cours"},
                },
            ],
        }

        # WHEN
        response = await authenticated_async_client.post(
            build_api_url("sites"), json=payload
        )

        # THEN
        assert response.status_code == 201, response.json()
        data = response.json()
        atteint = next(b for b in data["batiments"] if b["nom"] == "Bâtiment atteint")
        en_cours = next(b for b in data["batiments"] if b["nom"] == "Bâtiment en cours")
        assert atteint["hpe"]["niveauHpe"] == "atteint"
        assert atteint["hpe"]["dateAtteinteHpe"] == "2016-12-30"
        assert en_cours["hpe"]["niveauHpe"] == "en_cours"
        assert en_cours["hpe"]["referenceAudit"] is None
        assert en_cours["hpe"]["dateEnvisageeAtteinteHpe"] is None
        # non_renseigne > non_atteint > en_cours > atteint
        assert data["niveauHpe"] == "en_cours"

        stmt = select(Batiment).where(Batiment.site_id == data["id"])
        batiments_in_db = (await integration_db_session.execute(stmt)).scalars().all()
        assert {b.niveau_hpe for b in batiments_in_db} == {"atteint", "en_cours"}

    async def test_create_site_without_batiments(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site Sans Bâtiments",
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["nom"] == "Site Sans Bâtiments"
        assert data["surfaceTotale"] == 0  # 0 = no batiments
        assert (
            data["surfacesManquantes"] is None
        )  # NULL = concept doesn't apply without batiments
        assert data["batiments"] == []

    async def test_create_site_with_adresse_manuelle(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a payload with a manual address on the site and on its batiment
        WHEN creating a new site via POST
        THEN both manual addresses are stored with the site, no BAN address
             is linked and no adresse row is created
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

        payload = {
            "opId": str(op.id),
            "nom": "Site Adresse Manuelle",
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adresseManuelle": "  Lieu-dit Les Granges, 01000 Bourg  ",
            "batiments": [
                {
                    "nom": "Bâtiment A",
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
                    },
                    "rnbs": ["RNBA001"],
                    "adresseManuelle": "Ferme du Haut, 01000 Bourg",
                }
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201, response.content
        data = response.json()
        assert data["adresseManuelle"] == "Lieu-dit Les Granges, 01000 Bourg"
        assert data["adressePrincipale"] is None
        assert data["batiments"][0]["adresseManuelle"] == "Ferme du Haut, 01000 Bourg"
        assert data["batiments"][0]["adressePrincipale"] is None

        adresses = await integration_db_session.execute(select(Adresse))
        assert adresses.scalars().all() == []

    async def test_create_site_with_ban_and_manual_address_rejected(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a payload with both adressePrincipale and adresseManuelle
        WHEN creating a new site via POST
        THEN the request is rejected (422): a single address type at a time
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

        payload = {
            "opId": str(op.id),
            "nom": "Site Deux Adresses",
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": "92040_0000_9999",
            "adresseManuelle": "Lieu-dit Les Granges",
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422

    async def test_create_site_without_adresse_principale(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a valid payload without adressePrincipale (optional since IS-1826)
        WHEN creating a new site via POST
        THEN the site is created (201) with no address, flagged incomplete
             but localized thanks to its parcelle, and verification is not
             activated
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

        payload = {
            "opId": str(op.id),
            "nom": "Site Sans Adresse",
            "usagePrincipal": "administratif",
            "estVerifie": True,
            "parcelles": ["TEST_PARCELLE_001"],
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["nom"] == "Site Sans Adresse"
        assert data["adressePrincipale"] is None
        assert data["estIncomplet"] is True
        assert data["estNonLocalise"] is False
        # Verification cannot stay active without the required address
        assert data["estVerifie"] is False

        stmt = select(Site).where(Site.id == data["id"])
        result = await integration_db_session.execute(stmt)
        site_in_db = result.scalars().first()
        assert site_in_db is not None
        assert site_in_db.adresse_principale_id is None
        assert site_in_db.emprise is not None  # emprise still comes from parcelles

    async def test_create_site_validation_error(
        self, authenticated_async_client, integration_db_session
    ):
        """
        GIVEN an invalid payload (missing required fields)
        WHEN creating a new site via POST
        THEN should return 422 validation error
        """
        payload = {
            # Missing opId (required)
            "nom": "Site Invalide",
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422

    async def test_create_site_with_new_usage_key(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a SiteCreate payload using one of the IS-1151 new usage keys
        WHEN POST /sites is called
        THEN the site is created and the new key is persisted end-to-end
        (Pydantic -> service -> VARCHAR column -> response).
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP New Usage"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site Bibliotheque",
            "usagePrincipal": "bibliotheque_mediatheque",
            "parcelles": ["TEST_PARCELLE_NEW_USAGE"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        created = response.json()
        assert created["usagePrincipal"] == "bibliotheque_mediatheque"

        # Round-trip: refetch and confirm the value persisted untouched.
        get_response = await authenticated_async_client.get(
            build_api_url(f"sites/{created['id']}"),
        )
        assert get_response.status_code == 200
        assert get_response.json()["usagePrincipal"] == "bibliotheque_mediatheque"

    async def test_create_site_with_nonexistent_op(
        self, authenticated_async_client, integration_db_session
    ):
        adresse = await AdresseFactory.create(session=integration_db_session)

        nonexistent_op_id = "00000000-0000-0000-0000-000000000000"
        payload = {
            "opId": nonexistent_op_id,
            "nom": "Site avec OP inexistant",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        assert data["detail"][0]["loc"] == ["body", "opId"]
        assert nonexistent_op_id in data["detail"][0]["msg"]
        assert data["detail"][0]["type"] == "value_error.authorization"

    async def test_create_site_emprise_computed_from_parcelles(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un payload sans emprise mais avec des parcelles connues du référentiel
        WHEN: Création d'un site
        THEN: L'emprise est calculée côté backend (emprise de la parcelle renvoyée
              par le référentiel), jamais fournie par le client
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP with Emprise"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        # Distinct geometry returned by the referentiel for the parcelle
        referentiel_emprise = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.3522, 48.8566],
                        [2.3523, 48.8566],
                        [2.3523, 48.8567],
                        [2.3522, 48.8567],
                        [2.3522, 48.8566],
                    ]
                ]
            ],
        }
        referentiel_emprise_wkb = _multi_polygon_wkb(referentiel_emprise)

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            return ParcelleEmprisesResult(
                emprises={ref: referentiel_emprise_wkb for ref in refs},
                known_refs=set(refs),
                failed_refs=set(),
            )

        payload = {
            "opId": str(op.id),
            "nom": "Site avec Emprise",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 201
        data = response.json()

        # Verify site data
        assert data["nom"] == "Site avec Emprise"
        assert data["emprise"] is not None
        assert data["emprise"]["type"] == "MultiPolygon"
        assert data["emprise"]["coordinates"] == referentiel_emprise["coordinates"]

        stmt = select(Site).where(Site.id == data["id"])
        result = await integration_db_session.execute(stmt)
        site_in_db = result.scalar_one()
        assert site_in_db.emprise is not None

    async def test_create_site_emprise_union_of_multiple_parcelles(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un site créé avec plusieurs parcelles disjointes
        WHEN: Création d'un site
        THEN: L'emprise du site est l'union géométrique des emprises des parcelles
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP union emprises"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        rect_a = [
            (2.3522, 48.8566),
            (2.3523, 48.8566),
            (2.3523, 48.8567),
            (2.3522, 48.8567),
        ]
        rect_b = [
            (3.3522, 48.8566),
            (3.3523, 48.8566),
            (3.3523, 48.8567),
            (3.3522, 48.8567),
        ]

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            return ParcelleEmprisesResult(
                emprises={
                    "TEST_PARCELLE_001": _multi_polygon_wkb(
                        {
                            "type": "MultiPolygon",
                            "coordinates": [[[*rect_a, rect_a[0]]]],
                        }
                    ),
                    "TEST_PARCELLE_002": _multi_polygon_wkb(
                        {
                            "type": "MultiPolygon",
                            "coordinates": [[[*rect_b, rect_b[0]]]],
                        }
                    ),
                },
                known_refs=set(refs),
                failed_refs=set(),
            )

        payload = {
            "opId": str(op.id),
            "nom": "Site union parcelles",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001", "TEST_PARCELLE_002"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 201
        data = response.json()

        assert data["emprise"] is not None
        assert data["emprise"]["type"] == "MultiPolygon"
        # The union of the two parcelle rectangles is a MultiPolygon covering
        # both of them (geometry compared semantically: the union may reorder
        # / re-orient the rings).
        response_geom = shapely_shape(data["emprise"])
        expected_geom = MultiPolygon([Polygon(rect_a), Polygon(rect_b)])
        assert response_geom.equals(expected_geom)

    async def test_create_site_emprise_none_when_referentiel_has_no_geometry(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un payload dont les parcelles sont connues du référentiel mais sans géométrie
        WHEN: Création d'un site
        THEN: Le site est créé avec emprise=None, marqué incomplet mais localisé
              (la parcelle suffit)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP sans geometrie"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            return ParcelleEmprisesResult(
                emprises={},
                known_refs=set(refs),
                failed_refs=set(),
            )

        payload = {
            "opId": str(op.id),
            "nom": "Site sans geometrie",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 201
        data = response.json()
        assert data["emprise"] is None
        assert data["estIncomplet"] is True
        assert data["estNonLocalise"] is False

        stmt = select(Site).where(Site.id == data["id"])
        result = await integration_db_session.execute(stmt)
        site_in_db = result.scalar_one()
        assert site_in_db.emprise is None

    async def test_create_site_unknown_parcelle_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Une parcelle inconnue du référentiel cadastral
        WHEN: Création d'un site avec cette parcelle
        THEN: 422 ParcelleNotFoundError et aucun site ni parcelle persisté
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP parcelle inconnue"
        )
        op_id = op.id
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        async def fake_fetch(references, *, session=None):
            return ParcelleEmprisesResult(
                emprises={},
                known_refs=set(),
                failed_refs=set(),
            )

        payload = {
            "opId": str(op_id),
            "nom": "Site parcelle inconnue",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["PARCELLE_INCONNUE"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ParcelleNotFoundError"
        assert data["status_code"] == 422
        assert "PARCELLE_INCONNUE" in data["message"]

        # The transaction was rolled back: no site persisted. The op_id is
        # read before the request: the rollback inside the service expires
        # every ORM instance of the (shared) test session.
        stmt = select(Site).where(Site.op_id == op_id)
        result = await integration_db_session.execute(stmt)
        assert result.scalars().all() == []

    async def test_create_site_mixed_known_and_unknown_parcelles_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un mélange de parcelles connues et inconnues du référentiel
        WHEN: Création d'un site
        THEN: 422 ParcelleNotFoundError : une seule parcelle invalide suffit à
              invalider la requête
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP parcelles mixtes"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            return ParcelleEmprisesResult(
                emprises={
                    ref: DEFAULT_PARCELLE_EMPRISE_WKB
                    for ref in refs
                    if ref == "PARCELLE_CONNUE"
                },
                known_refs={"PARCELLE_CONNUE"},
                failed_refs=set(),
            )

        payload = {
            "opId": str(op.id),
            "nom": "Site parcelles mixtes",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["PARCELLE_CONNUE", "PARCELLE_INCONNUE"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ParcelleNotFoundError"
        assert "PARCELLE_INCONNUE" in data["message"]
        assert "PARCELLE_CONNUE" not in data["message"]

    async def test_create_site_referentiel_failure_returns_503(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: L'API référentiels est indisponible pour les parcelles demandées
        WHEN: Création d'un site
        THEN: 503 est retourné et aucun site n'est persisté
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP referentiel KO"
        )
        op_id = op.id
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        async def fake_fetch(references, *, session=None):
            raise ReferentielUnavailableError("fetch_parcelle")

        payload = {
            "opId": str(op_id),
            "nom": "Site referentiel KO",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.post(
                build_api_url("sites"),
                json=payload,
            )

        assert response.status_code == 503
        data = response.json()
        assert data["name"] == "ReferentielUnavailableError"
        assert data["status_code"] == 503

        # The transaction was rolled back: no site persisted. The op_id is
        # read before the request: the rollback inside the service expires
        # every ORM instance of the (shared) test session.
        stmt = select(Site).where(Site.op_id == op_id)
        result = await integration_db_session.execute(stmt)
        assert result.scalars().all() == []

    async def test_create_batiment_without_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un batiment sans emprise/rnbs
        WHEN: Création d'un site avec ce batiment
        THEN: Doit retourner 422 validation error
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site avec Bâtiment sans Emprise",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [
                {
                    "nom": "Bâtiment sans Emprise",
                    "usagePrincipal": "ecole",
                    "surfacePlancher": 300.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "adressePrincipale": adresse_batiment.cle_interop_ban,
                }
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        # Should error on missing emprise or rnbs
        error_str = str(data).lower()
        assert "emprise" in error_str or "rnbs" in error_str

    async def test_create_site_with_batiments_with_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        batiment_emprise = {
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [2.2598, 48.9336],
                        [2.2599, 48.9336],
                        [2.2599, 48.9337],
                        [2.2598, 48.9337],
                        [2.2598, 48.9336],
                    ]
                ]
            ],
        }

        payload = {
            "opId": str(op.id),
            "nom": "Site avec Bâtiments",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [
                {
                    "nom": "Bâtiment avec Emprise",
                    "emprise": batiment_emprise,
                    "rnbs": ["RNB001"],
                    "usagePrincipal": "ecole",
                    "surfacePlancher": 400.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "adressePrincipale": adresse_batiment.cle_interop_ban,
                }
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()

        # Verify batiment emprise in response
        assert len(data["batiments"]) == 1
        batiment = data["batiments"][0]
        assert batiment["nom"] == "Bâtiment avec Emprise"
        assert batiment["emprise"] is not None
        assert batiment["emprise"]["type"] == "MultiPolygon"
        assert len(batiment["emprise"]["coordinates"]) == 1

        # Verify batiment emprise persisted in database
        stmt = select(Batiment).where(Batiment.id == batiment["id"])
        result = await integration_db_session.execute(stmt)
        batiment_in_db = result.scalar_one()
        assert batiment_in_db.emprise is not None

    async def test_create_site_with_parcelles_and_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP with Parcelles"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment_a = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment_b = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site avec Parcelles et RNBs",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "adressePrincipale": adresse.cle_interop_ban,
            "parcelles": ["075056000AB0123", "075056000AB0124", "075056000AB0125"],
            "batiments": [
                {
                    "nom": "Bâtiment A",
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [[[0, 0], [0.5, 0], [0.5, 0.5], [0, 0.5], [0, 0]]]
                        ],
                    },
                    "usagePrincipal": "ecole",
                    "surfacePlancher": 500.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "adressePrincipale": adresse_batiment_a.cle_interop_ban,
                    "rnbs": ["RNB001", "RNB002"],
                },
                {
                    "nom": "Bâtiment B",
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [[[0.5, 0], [1, 0], [1, 0.5], [0.5, 0.5], [0.5, 0]]]
                        ],
                    },
                    "usagePrincipal": "administratif",
                    "surfacePlancher": 300.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "adressePrincipale": adresse_batiment_b.cle_interop_ban,
                    "rnbs": ["RNB003"],
                },
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()

        # Verify site data
        assert data["nom"] == "Site avec Parcelles et RNBs"
        assert len(data["parcelles"]) == 3
        parcelle_refs = {p["referenceCadastrale"] for p in data["parcelles"]}
        assert parcelle_refs == {
            "075056000AB0123",
            "075056000AB0124",
            "075056000AB0125",
        }

        # Verify batiments RNBs in response
        assert len(data["batiments"]) == 2
        batiment_a = next(b for b in data["batiments"] if b["nom"] == "Bâtiment A")
        batiment_b = next(b for b in data["batiments"] if b["nom"] == "Bâtiment B")

        assert len(batiment_a["rnbs"]) == 2
        rnb_ids_a = {r["rnbId"] for r in batiment_a["rnbs"]}
        assert rnb_ids_a == {"RNB001", "RNB002"}

        assert len(batiment_b["rnbs"]) == 1
        assert batiment_b["rnbs"][0]["rnbId"] == "RNB003"

        # Verify parcelles persisted in database
        stmt = select(SiteParcelle).where(SiteParcelle.site_id == data["id"])
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = result.scalars().all()
        assert len(parcelles_in_db) == 3
        parcelle_refs_db = {p.reference_cadastrale for p in parcelles_in_db}
        assert parcelle_refs_db == {
            "075056000AB0123",
            "075056000AB0124",
            "075056000AB0125",
        }

        # Verify BatimentRNB associations persisted in database
        stmt_rnb_a = select(BatimentRNB).where(
            BatimentRNB.batiment_id == batiment_a["id"]
        )
        result_rnb_a = await integration_db_session.execute(stmt_rnb_a)
        rnbs_a_in_db = result_rnb_a.scalars().all()
        assert len(rnbs_a_in_db) == 2
        rnb_ids_a_db = {r.rnb_id for r in rnbs_a_in_db}
        assert rnb_ids_a_db == {"RNB001", "RNB002"}

        stmt_rnb_b = select(BatimentRNB).where(
            BatimentRNB.batiment_id == batiment_b["id"]
        )
        result_rnb_b = await integration_db_session.execute(stmt_rnb_b)
        rnbs_b_in_db = result_rnb_b.scalars().all()
        assert len(rnbs_b_in_db) == 1
        assert rnbs_b_in_db[0].rnb_id == "RNB003"

    async def test_create_site_without_parcelles_and_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un site sans parcelles et un batiment sans rnbs/emprise
        WHEN: Création d'un site
        THEN: Doit retourner 422 validation error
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        adresse_batiment = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site sans Parcelles ni RNBs",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [
                {
                    "nom": "Bâtiment Sans RNB",
                    "surfacePlancher": 200.0,
                    "surfaceChauffee": None,
                    "surfaceRefroidie": None,
                    "adressePrincipale": adresse_batiment.cle_interop_ban,
                }
            ],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        # Should error on missing parcelles or batiment fields (emprise/rnbs)
        error_str = str(data).lower()
        assert "parcelles" in error_str or "emprise" in error_str or "rnbs" in error_str

    async def test_create_site_fetches_parcelles_before_any_db_write(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """
        GIVEN: Un payload de création avec une adresse complète (créée en
              base locale, sans appel au référentiel adresse)
        WHEN: POST /sites déclenche l'appel au référentiel des parcelles
        THEN: L'appel HTTP a lieu avant toute écriture en base (aucun
              INSERT/UPDATE/DELETE exécuté) : la transaction d'écriture n'est
              pas encore ouverte, donc un timeout de l'API ne bloque pas le
              pool pendant qu'une transaction est ouverte
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP ordre fetch"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "opId": str(op.id),
            "nom": "Site ordre fetch",
            "usagePrincipal": "administratif",
            "parcelles": ["TEST_PARCELLE_001"],
            "adressePrincipale": {
                "cleInteropBan": "94033_0000_00099",
                "numero": 7,
                "rep": None,
                "nomVoie": "Rue de l'Ordre",
                "codePostal": "94120",
                "codeInsee": "94033",
                "nomCommune": "Fontenay-sous-Bois",
                "position": {"type": "Point", "coordinates": [2.4697, 48.8566]},
            },
            "batiments": [],
        }

        writes_seen_by_fetch: list[list[str]] = []

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            writes_seen_by_fetch.append(
                [statement for statement in executed if is_write_statement(statement)]
            )
            return ParcelleEmprisesResult(
                emprises={ref: DEFAULT_PARCELLE_EMPRISE_WKB for ref in refs},
                known_refs=set(refs),
                failed_refs=set(),
            )

        with record_sql_statements(integration_engine) as executed:
            with patch(
                "app.services.referentiel.fetch_parcelles_emprises_batch",
                side_effect=fake_fetch,
            ):
                response = await authenticated_async_client.post(
                    build_api_url("sites"), json=payload
                )

        assert response.status_code == 201
        # The referentiel was queried exactly once, before any write.
        assert writes_seen_by_fetch == [[]]
        # Sanity check: the request did write afterwards.
        assert any(is_write_statement(statement) for statement in executed)


class TestCreateSiteWithReferentielSample:
    """Site creation against the referentiel tables (the e2e stack's setup).

    Unlike the rest of the module, these tests do not stub
    ``fetch_parcelles_emprises_batch``: they exercise the real read path over
    the factory sample loaded into the ``referentiel_*`` tables, which is what
    the e2e stack runs.
    """

    @pytest.fixture(autouse=True)
    async def mock_parcelle_referentiel(self, integration_db_session):
        """Drop the module stub and load the sample the reads answer from."""
        await create_referentiel_sample(integration_db_session)

    async def test_create_site_computes_emprise_from_the_referentiel(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Les tables référentielles chargées
        WHEN: Création d'un site avec une parcelle connue
        THEN: Le site est créé et son emprise calculée depuis le référentiel
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP e2e referentiel"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site e2e referentiel",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": [PARCELLE_KEY],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 201, response.content
        data = response.json()
        assert data["emprise"] is not None
        assert data["emprise"]["type"] == "MultiPolygon"

    async def test_create_site_with_unknown_parcelle_stays_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Les tables référentielles chargées
        WHEN: Création d'un site avec une parcelle inconnue
        THEN: L'API répond 422
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP e2e referentiel inconnu"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        payload = {
            "opId": str(op.id),
            "nom": "Site e2e referentiel inconnu",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["940800000Z9999"],
            "adressePrincipale": adresse.cle_interop_ban,
            "batiments": [],
        }

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json=payload,
        )

        assert response.status_code == 422, response.content


class TestUpdateSite:
    async def test_update_site(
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site de Test",
            adresse_principale=adresse,
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL123456",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=pdl,
            site=site,
            percentage=100,
        )

        new_adresse = await AdresseFactory.create(session=integration_db_session)
        payload = {
            "nom": "New name",
            "usagePrincipal": "autres",
            "adressePrincipale": new_adresse.cle_interop_ban,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json=payload,
        )
        assert response.status_code == 200
        assert response.json() == {
            "id": str(site.id),
            "opId": str(op.id),
            "nom": "New name",
            "estVerifie": False,
            "estIncomplet": True,
            "surfaceTotale": 0.0,
            "surfacesManquantes": None,
            "niveauHpe": None,
            "emprise": {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [0, 0],
                            [1, 0],
                            [1, 1],
                            [0, 1],
                            [0, 0],
                        ]
                    ]
                ],
            },
            "parcelles": [],
            "usagePrincipal": "autres",
            "adressePrincipale": {
                "cleInteropBan": new_adresse.cle_interop_ban,
                "codeInsee": new_adresse.code_insee,
                "codePostal": new_adresse.code_postal,
                "nomCommune": new_adresse.nom_commune,
                "nomVoie": new_adresse.nom_voie,
                "numero": int(new_adresse.numero),
                "rep": None,
                "nomLieuDit": None,
                "position": {
                    "type": "Point",
                    "coordinates": [2.4255611, 48.8481729],
                },
            },
            "adresseImport": None,
            "adresseManuelle": None,
            "parcellesImport": None,
            # The factory site has no parcelle, hence it is not localized
            "estNonLocalise": True,
            "motifAjustement": "site_sans_station",
            "pdls": [
                {"id": str(pdl.id), "pdlIdentifier": "PDL123456"},
            ],
            "batimentsReconfiguration": None,
            # The refresh queued by the PATCH lives in the in-memory connector
            # of the tests, not in procrastinate_jobs: nothing pending here.
            "ajustementClimatique": {
                "stationMeteoId": None,
                "stationNom": None,
                "statutNormale": None,
                "estStationRemplacee": None,
                "motifAbsence": "site_sans_station",
                "estApproximatif": False,
                "recalculEnCours": False,
            },
        }

    async def test_update_site_with_new_address_str(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with no address
        WHEN PATCH with a cle_interop_ban string (address already in DB)
        THEN the address is linked and the site is updated (200)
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
            nom="Site sans adresse",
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
            build_api_url(f"sites/{site.id}"),
            json=payload,
        )
        assert response.status_code == 200, response.content
        assert (
            response.json()["adressePrincipale"]["cleInteropBan"]
            == "92025_0159_00005_d"
        )
        assert response.json()["adressePrincipale"]["nomCommune"] == "Colombes"

    async def test_update_site_manual_address_clears_ban_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a BAN address
        WHEN PATCH with adresseManuelle
        THEN the manual address is stored, the BAN address is cleared and the
             site stays localized (emprise + manual address)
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session, op=op, adresse_principale=adresse
        )
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"adresseManuelle": "Lieu-dit Les Granges"},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adresseManuelle"] == "Lieu-dit Les Granges"
        assert data["adressePrincipale"] is None

        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id}")
        )
        assert response.json()["items"][0]["adresseManuelle"] == "Lieu-dit Les Granges"

    async def test_update_site_manual_address_clears_import_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site holding an import address not recognized by BAN
        WHEN PATCH with adresseManuelle (the import address reconfirmed)
        THEN the manual address is stored and the import address is cleared,
             parcellesImport being left untouched (200)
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
            adresse_principale=None,
            adresse_label_import="1 Rue du Port",
            code_postal_import="44470",
            nom_commune_import="Carquefou",
            parcelles_import="AB 123",
        )
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"adresseManuelle": "1 Rue du Port 44470 Carquefou"},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adresseManuelle"] == "1 Rue du Port 44470 Carquefou"
        assert data["adresseImport"] is None
        assert data["adressePrincipale"] is None
        assert data["parcellesImport"] == "AB 123"

    async def test_update_site_ban_address_keeps_import_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site holding an import address not recognized by BAN
        WHEN PATCH with a cle_interop_ban
        THEN the BAN address is linked and the import address is kept (200)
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        cle_interop_ban = adresse.cle_interop_ban
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            adresse_principale=None,
            adresse_label_import="1 Rue du Port",
        )
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"adressePrincipale": cle_interop_ban},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adressePrincipale"]["cleInteropBan"] == cle_interop_ban
        assert data["adresseImport"]["label"] == "1 Rue du Port"

    async def test_update_site_ban_address_clears_manual_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a manual address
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            adresse_principale=None,
            adresse_manuelle="Lieu-dit Les Granges",
        )
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"adressePrincipale": adresse.cle_interop_ban},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adressePrincipale"]["cleInteropBan"] == adresse.cle_interop_ban
        assert data["adresseManuelle"] is None

    async def test_update_site_clear_all_addresses(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site with a parcelle and a manual address
        WHEN PATCH with adresseManuelle blank
        THEN the site has no address at all and stays localized (200)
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
            adresse_principale=None,
            adresse_manuelle="Lieu-dit Les Granges",
        )
        _ = await SiteParcelleFactory.create(session=integration_db_session, site=site)
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"adresseManuelle": "  "},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["adresseManuelle"] is None
        assert data["adressePrincipale"] is None
        assert data["estNonLocalise"] is False

    async def test_update_site_ban_and_manual_address_rejected(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN a site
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
        site_id = site.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={
                "adressePrincipale": "92040_0000_9999",
                "adresseManuelle": "Lieu-dit Les Granges",
            },
        )

        assert response.status_code == 422

    async def test_update_site_cannot_modify_verifie(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site
        WHEN: PATCH with est_verifie field is sent
        THEN: Returns 422 (est_verifie field not allowed in update)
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
        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site de Test",
            adresse_principale=adresse,
        )

        payload = {
            "nom": "New name",
            "estVerifie": True,  # This field should be rejected
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json=payload,
        )

        # est_verifie field is not in SiteUpdate schema, so it's ignored by Pydantic
        # The response should still be 200 but est_verifie should remain False
        assert response.status_code == 200
        assert response.json()["estVerifie"] is False

    async def test_update_site_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test updating a site without permission returns 404."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site de Test",
            adresse_principale=adresse,
        )

        new_adresse = await AdresseFactory.create(session=integration_db_session)
        payload = {
            "nom": "New name",
            "usagePrincipal": "autres",
            "adressePrincipale": new_adresse.cle_interop_ban,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json=payload,
        )
        assert response.status_code == 404

    async def test_update_verified_site_removing_address_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with address and usage
        WHEN: PATCH removes the address (sets to null)
        THEN: Site verification is deactivated (est_verifie=false)
        """
        from app.enums.usage_batiment import UsageBatimentEnum

        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Vérifié",
            adresse_principale=adresse,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        await integration_db_session.commit()

        # Remove address via PATCH
        payload = {
            "adressePrincipale": None,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json=payload,
        )

        assert response.status_code == 200
        assert response.json()["estVerifie"] is False

        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_update_verified_site_removing_usage_deactivates_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A verified site with address and usage
        WHEN: PATCH removes the usage (sets to null)
        THEN: Site verification is deactivated (est_verifie=false)
        """
        from app.enums.usage_batiment import UsageBatimentEnum

        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

        adresse = await AdresseFactory.create(session=integration_db_session)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site Vérifié",
            adresse_principale=adresse,
            usage_principal=UsageBatimentEnum.ecole,
            est_verifie=True,
        )
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )

        await integration_db_session.commit()

        # Remove usage via PATCH
        payload = {
            "usagePrincipal": None,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json=payload,
        )

        assert response.status_code == 200
        assert response.json()["estVerifie"] is False

        await integration_db_session.refresh(site)
        assert site.est_verifie is False

    async def test_update_site_nom_cannot_be_cleared(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site
        WHEN: PATCH with nom=null
        THEN: 422 (not 500) ; the name is mandatory and the site is unchanged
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
            session=integration_db_session, op=op, nom="Site avec nom"
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"nom": None},
        )

        assert response.status_code == 422, response.content
        assert "Le nom ne peut pas être null" in response.text

        await integration_db_session.refresh(site)
        assert site.nom == "Site avec nom"

    async def test_update_site_parcelles_cannot_be_cleared(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with parcelles and a computed emprise
        WHEN: PATCH with parcelles=null or parcelles=[]
        THEN: 422 in both cases ; les parcelles et l'emprise restent
              inchangées (seul l'import en masse crée des sites sans parcelle)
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
            nom="Site with Parcelles",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="TEST001"
        )
        await integration_db_session.commit()
        assert site.emprise is not None
        old_emprise_wkb = site.emprise

        for payload in ({"parcelles": None}, {"parcelles": []}):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json=payload,
            )
            assert response.status_code == 422, payload

        # Neither the parcelles nor the derived emprise changed
        stmt = select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = {p.reference_cadastrale for p in result.scalars().all()}
        assert parcelles_in_db == {"TEST001"}

        await integration_db_session.refresh(site)
        assert to_shape(site.emprise).equals(to_shape(old_emprise_wkb))

    async def test_update_site_parcelles_recompute_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site
        WHEN: PATCH with new parcelles only (no emprise in the payload)
        THEN: The emprise is recomputed server-side from the referentiel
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
            nom="Site with Emprise and Parcelles",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session,
            site=site,
            reference_cadastrale="OLD_PARCELLE",
        )
        await integration_db_session.commit()

        # Distinct geometry the referentiel returns for the new parcelle
        referentiel_emprise = {
            "type": "MultiPolygon",
            "coordinates": [[[[2, 48], [3, 48], [3, 49], [2, 49], [2, 48]]]],
        }

        async def fake_fetch(references, *, session=None):
            refs = list(dict.fromkeys(references))
            return ParcelleEmprisesResult(
                emprises={ref: _multi_polygon_wkb(referentiel_emprise) for ref in refs},
                known_refs=set(refs),
                failed_refs=set(),
            )

        new_parcelles = ["NEW_PARCELLE_1"]

        payload = {
            "parcelles": new_parcelles,
        }
        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json=payload,
            )
        assert response.status_code == 200
        data = response.json()

        # The emprise in the response is the referentiel-computed one
        assert data["emprise"] == referentiel_emprise

        # Verify parcelles in response
        parcelle_refs = {p["referenceCadastrale"] for p in data["parcelles"]}
        assert parcelle_refs == set(new_parcelles)

        # Verify in database
        await integration_db_session.refresh(site)
        assert site.emprise is not None
        assert to_shape(site.emprise).equals(shapely_shape(referentiel_emprise))

        stmt = select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = result.scalars().all()
        assert len(parcelles_in_db) == 1
        parcelle_refs_db = {p.reference_cadastrale for p in parcelles_in_db}
        assert parcelle_refs_db == set(new_parcelles)

    async def test_update_site_referentiel_failure_keeps_existing_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with an emprise and parcelles
        WHEN: PATCH with new parcelles while the referentiel is unreadable
        THEN: 503 is returned and neither the emprise nor the parcelles changed
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP referentiel KO"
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
            nom="Site emprise preserve",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session,
            site=site,
            reference_cadastrale="OLD_PARCELLE",
        )
        await integration_db_session.commit()
        old_emprise_wkb = site.emprise

        async def fake_fetch(references, *, session=None):
            raise ReferentielUnavailableError("fetch_parcelle")

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json={"parcelles": ["NEW_PARCELLE_1"]},
            )

        assert response.status_code == 503
        assert response.json()["name"] == "ReferentielUnavailableError"

        await integration_db_session.refresh(site)
        assert site.emprise is not None
        assert to_shape(site.emprise).equals(to_shape(old_emprise_wkb))

        stmt = select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = {p.reference_cadastrale for p in result.scalars().all()}
        assert parcelles_in_db == {"OLD_PARCELLE"}

    async def test_update_site_unknown_parcelle_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: A site with an emprise and parcelles
        WHEN: PATCH with a parcelle unknown to the referentiel
        THEN: 422 ParcelleNotFoundError and neither the emprise nor the
              parcelles changed
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP parcelle inconnue"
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
            nom="Site emprise preservee",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session,
            site=site,
            reference_cadastrale="OLD_PARCELLE",
        )
        await integration_db_session.commit()
        old_emprise_wkb = site.emprise

        async def fake_fetch(references, *, session=None):
            return ParcelleEmprisesResult(
                emprises={},
                known_refs=set(),
                failed_refs=set(),
            )

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json={"parcelles": ["PARCELLE_INCONNUE"]},
            )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ParcelleNotFoundError"
        assert "PARCELLE_INCONNUE" in data["message"]

        await integration_db_session.refresh(site)
        assert site.emprise is not None
        assert to_shape(site.emprise).equals(to_shape(old_emprise_wkb))

        stmt = select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = {p.reference_cadastrale for p in result.scalars().all()}
        assert parcelles_in_db == {"OLD_PARCELLE"}

    async def test_update_site_fetches_parcelles_before_any_db_write(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        """
        GIVEN: Un PATCH qui met à jour à la fois l'adresse (nouvelle clé BAN,
              importée via le référentiel adresse) et les parcelles
        WHEN: L'appel au référentiel des parcelles est déclenché
        THEN: Il a lieu avant l'import/adresse et donc avant toute écriture en
              base : l'appel HTTP n'immobilise pas une transaction ouverte
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP ordre fetch update"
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
            nom="Site ordre fetch update",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="OLD"
        )
        await integration_db_session.commit()

        new_adresse_key = "94033_0000_00098"

        async def fake_fetch_adresses(*, cle_interop_bans, **kwargs):
            return _fake_adresse_api_data(cle_interop_bans)

        writes_seen_by_fetch: list[list[str]] = []

        async def fake_fetch_parcelles(references, *, session=None):
            refs = list(dict.fromkeys(references))
            writes_seen_by_fetch.append(
                [statement for statement in executed if is_write_statement(statement)]
            )
            return ParcelleEmprisesResult(
                emprises={ref: DEFAULT_PARCELLE_EMPRISE_WKB for ref in refs},
                known_refs=set(refs),
                failed_refs=set(),
            )

        with record_sql_statements(integration_engine) as executed:
            with (
                patch(
                    "app.services.referentiel.fetch_parcelles_emprises_batch",
                    side_effect=fake_fetch_parcelles,
                ),
                patch(
                    "app.services.adresse.fetch_adresses_data",
                    AsyncMock(side_effect=fake_fetch_adresses),
                ),
            ):
                response = await authenticated_async_client.patch(
                    build_api_url(f"sites/{site.id!s}"),
                    json={
                        "adressePrincipale": new_adresse_key,
                        "parcelles": ["NEW_PARCELLE"],
                    },
                )

        assert response.status_code == 200
        # The referentiel was queried exactly once, before any write: the new
        # address had not been inserted yet.
        assert writes_seen_by_fetch == [[]]
        assert response.json()["adressePrincipale"]["cleInteropBan"] == new_adresse_key
        # Sanity check: the request did write afterwards.
        assert any(is_write_statement(statement) for statement in executed)

    async def test_update_site_referentiel_failure_persists_no_new_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Un PATCH qui change l'adresse (nouvelle clé BAN à importer via
              le référentiel) et les parcelles, alors que le référentiel des
              parcelles échoue
        WHEN: update_site est appelé
        THEN: 503 ; l'adresse importée n'est pas persistée et le site reste
              inchangé (rollback + fetch avant écriture)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP rollback update"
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
            nom="Site rollback update",
        )
        await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="OLD"
        )
        await integration_db_session.commit()
        old_adresse_id = site.adresse_principale_id
        old_emprise_wkb = site.emprise

        new_adresse_key = "94033_0000_00097"

        async def fake_fetch_adresses(*, cle_interop_bans, **kwargs):
            return _fake_adresse_api_data(cle_interop_bans)

        async def fake_fetch_parcelles(references, *, session=None):
            raise ReferentielUnavailableError("fetch_parcelle")

        with (
            patch(
                "app.services.referentiel.fetch_parcelles_emprises_batch",
                side_effect=fake_fetch_parcelles,
            ),
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(side_effect=fake_fetch_adresses),
            ),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json={
                    "adressePrincipale": new_adresse_key,
                    "parcelles": ["NEW_PARCELLE"],
                },
            )

        assert response.status_code == 503
        assert response.json()["name"] == "ReferentielUnavailableError"

        # The address import was not persisted
        stmt = select(Adresse).where(Adresse.cle_interop_ban == new_adresse_key)
        result = await integration_db_session.execute(stmt)
        assert result.scalars().first() is None

        # The site is unchanged
        await integration_db_session.refresh(site)
        assert site.adresse_principale_id == old_adresse_id
        assert to_shape(site.emprise).equals(to_shape(old_emprise_wkb))

        stmt = select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        result = await integration_db_session.execute(stmt)
        parcelles_in_db = {p.reference_cadastrale for p in result.scalars().all()}
        assert parcelles_in_db == {"OLD"}


class TestDeleteSite:
    async def test_delete_site(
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
        _ = await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="9999999999"
        )
        batiment = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Test Batiment 001",
            surface_plancher=100.0,
        )
        _ = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment,
        )
        _ = await BatimentRNBFactory.create(
            session=integration_db_session,
            batiment=batiment,
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL123456",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=pdl,
            site=site,
            percentage=100,
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}"),
        )
        assert response.status_code == 204

        ###
        # Validate that the site is no longer present
        ###
        response = await authenticated_async_client.get(
            build_api_url(f"sites?opId={op.id!s}")
        )
        assert response.status_code == 200
        assert response.json()["items"] == []

        ###
        # Validate that the PDL still exists but its distribution rows
        # were cascade-deleted with the site (PDL becomes orphan).
        ###
        await integration_db_session.refresh(pdl, ["distribution"])
        assert pdl.distribution == []

        ###
        # Validate that batiments are deleted
        ###
        assert (
            await integration_db_session.execute(
                select(exists(Batiment).where(Batiment.id == batiment.id))
            )
        ).scalar() is False
        assert (
            await integration_db_session.execute(
                select(
                    exists(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
                )
            )
        ).scalar() is False
        assert (
            await integration_db_session.execute(
                select(exists(SiteParcelle).where(SiteParcelle.site_id == site.id))
            )
        ).scalar() is False

    async def test_delete_site_access_denied(
        self, authenticated_async_client, integration_db_session
    ):
        """Test deleting a site without permission returns 404."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP for Batiments"
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site de Test",
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}"),
        )
        assert response.status_code == 404


class TestSupprimerSite:
    async def test_supprimer_site_with_pdl_supprimer(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Supprimer"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Suppr"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_SUPPR_001",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )
        assert response.status_code == 204

        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site.id))
            )
        ).scalar() is False

        assert (
            await integration_db_session.execute(
                select(exists(PDL).where(PDL.id == pdl.id))
            )
        ).scalar() is False

    async def test_supprimer_site_with_pdl_dissocier(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Dissocier"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Dissoc"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_DISSOC_001",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}"),
        )
        assert response.status_code == 204

        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site.id))
            )
        ).scalar() is False

        await integration_db_session.refresh(pdl, ["distribution"])
        assert pdl.distribution == []

    async def test_supprimer_site_multisite_pdl_conflict(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP MS Conflict"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site A"
        )
        site_b = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site B"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_MS_001",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=60
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_b, percentage=40
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site_a.id!s}"),
            params={"deletePdlIds": [str(pdl.id)]},
        )
        assert response.status_code == 409

        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site_a.id))
            )
        ).scalar() is True

    async def test_supprimer_site_multisite_pdl_dissocier_ok(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP MS Dissoc"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS A"
        )
        site_b = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site MS B"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_MS_DISSOC",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=60
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_b, percentage=40
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site_a.id!s}"),
        )
        assert response.status_code == 204

        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site_a.id))
            )
        ).scalar() is False

        remaining = (
            (
                await integration_db_session.execute(
                    select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(remaining) == 1
        assert remaining[0].site_id == site_b.id

    async def test_supprimer_site_default_dissocier(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Default"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Site Default"
        )
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_DEFAULT_001",
            unit="kwh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}"),
        )
        assert response.status_code == 204

        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site.id))
            )
        ).scalar() is False

        assert (
            await integration_db_session.execute(
                select(exists(PDL).where(PDL.id == pdl.id))
            )
        ).scalar() is True


class TestSupprimerSiteDissociationBatiments:
    """DELETE /sites/{id}: kept PDLs in batiments mode are dissociated
    explicitly (IS-1846), sites-mode PDLs keep the cascade behaviour."""

    async def _rows(self, session, pdl_id):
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

    async def test_multi_site_batiments_mode_switches_remaining_sites(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a PDL 40 % B1 + 30 % B2 (site A), 20 % B3 + 10 % B4 (site B)
        WHEN site A is deleted
        THEN the PDL is in sites mode with a single row B = 30 % and no row
        for the deleted site."""
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP MS Bat"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        b4 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_MS_BAT",
            unit="kwh",
        )
        for bat, pct in ((b1, 40), (b2, 30), (b3, 20), (b4, 10)):
            await DistributionPDLBatimentsFactory.create(
                session=integration_db_session, pdl=pdl, batiment=bat, percentage=pct
            )
        await integration_db_session.commit()

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site_a.id!s}")
        )

        assert response.status_code == 204, response.content
        assert (
            await integration_db_session.execute(
                select(exists(Site).where(Site.id == site_a.id))
            )
        ).scalar() is False
        assert await self._rows(integration_db_session, pdl.id) == {
            (site_b.id, None, 30)
        }

    async def test_mono_site_batiments_mode_becomes_orphan(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Mono Bat"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site)
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_MONO_BAT",
            unit="kwh",
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=b1, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.delete(
            build_api_url(f"sites/{site.id!s}")
        )

        assert response.status_code == 204, response.content
        assert (
            await integration_db_session.execute(
                select(exists(PDL).where(PDL.id == pdl.id))
            )
        ).scalar() is True
        assert await self._rows(integration_db_session, pdl.id) == set()


class TestBatchDeleteSites:
    """POST /sites/batch-delete (IS-1911): per-site, non atomic, PDLs never
    deleted but dissociated and reported per site."""

    URL = build_api_url("sites/batch-delete")

    async def _rows(self, session, pdl_id):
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

    async def _site_exists(self, session, site_id) -> bool:
        return (
            await session.execute(select(exists(Site).where(Site.id == site_id)))
        ).scalar()

    async def _pdl_exists(self, session, pdl_id) -> bool:
        return (
            await session.execute(select(exists(PDL).where(PDL.id == pdl_id)))
        ).scalar()

    async def _op_with_editor(self, session, user, nom):
        op = await OrganismePublicFactory.create(session=session, nom=nom)
        await UserRoleFactory.create(
            session=session, organisme_public=op, user=user, role=RoleEnum.editor
        )
        return op

    async def test_all_success_pdls_kept_and_dissociated(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN site A (sites-mode PDL 100 % + multi-site sites-mode PDL 60/40
        with site B) and site C (one batiment, batiments-mode mono-site PDL)
        WHEN A and C are deleted in one batch
        THEN both are gone, every PDL survives, the dissociated and orphan
        PDLs are reported per site and B keeps its row."""
        op = await self._op_with_editor(integration_db_session, new_user, "OP Batch")
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        site_c = await SiteFactory.create(session=integration_db_session, op=op)
        pdl_mono = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_B_MONO",
            unit="kWh",
        )
        pdl_multi = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_B_MULTI",
            unit="kWh",
        )
        pdl_bat = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_B_BAT",
            unit="kWh",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_mono, site=site_a, percentage=100
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_multi, site=site_a, percentage=60
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_multi, site=site_b, percentage=40
        )
        bat_c = await BatimentFactory.create(
            session=integration_db_session, site=site_c
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl_bat, batiment=bat_c, percentage=100
        )
        conso = await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl_bat
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            self.URL, json={"siteIds": [str(site_a.id), str(site_c.id)]}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 2
        assert body["sitesSupprimes"] == 2
        assert body["sitesEnEchec"] == 0
        assert [r["siteId"] for r in body["resultats"]] == [
            str(site_a.id),
            str(site_c.id),
        ]

        item_a, item_c = body["resultats"]
        assert item_a["statut"] == "success"
        assert item_a["raison"] is None
        assert set(item_a["pdlsDissocies"]) == {str(pdl_mono.id), str(pdl_multi.id)}
        assert item_a["pdlsOrphelins"] == [str(pdl_mono.id)]
        assert item_a["pdlsBasculesModeSite"] == []
        assert item_c["statut"] == "success"
        assert item_c["pdlsDissocies"] == [str(pdl_bat.id)]
        assert item_c["pdlsOrphelins"] == [str(pdl_bat.id)]
        assert item_c["pdlsBasculesModeSite"] == []

        assert await self._site_exists(integration_db_session, site_a.id) is False
        assert await self._site_exists(integration_db_session, site_c.id) is False
        assert await self._site_exists(integration_db_session, site_b.id) is True
        for pdl in (pdl_mono, pdl_multi, pdl_bat):
            assert await self._pdl_exists(integration_db_session, pdl.id) is True
        assert (
            await integration_db_session.execute(
                select(exists(ConsommationPDL).where(ConsommationPDL.id == conso.id))
            )
        ).scalar() is True
        assert await self._rows(integration_db_session, pdl_mono.id) == set()
        assert await self._rows(integration_db_session, pdl_multi.id) == {
            (site_b.id, None, 40)
        }
        assert await self._rows(integration_db_session, pdl_bat.id) == set()

    async def test_multi_site_batiments_mode_switch_reported(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a PDL 40 % B1 + 30 % B2 (site A), 20 % B3 + 10 % B4 (site B)
        WHEN site A is deleted through the batch route
        THEN the item reports the switch to sites mode with B = 30 %."""
        op = await self._op_with_editor(integration_db_session, new_user, "OP Batch MS")
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b2 = await BatimentFactory.create(session=integration_db_session, site=site_a)
        b3 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        b4 = await BatimentFactory.create(session=integration_db_session, site=site_b)
        pdl = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_B_MS_BAT",
            unit="kWh",
        )
        for bat, pct in ((b1, 40), (b2, 30), (b3, 20), (b4, 10)):
            await DistributionPDLBatimentsFactory.create(
                session=integration_db_session, pdl=pdl, batiment=bat, percentage=pct
            )
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            self.URL, json={"siteIds": [str(site_a.id)]}
        )

        assert response.status_code == 200, response.content
        (item,) = response.json()["resultats"]
        assert item["statut"] == "success"
        assert item["pdlsDissocies"] == []
        assert item["pdlsOrphelins"] == []
        assert item["pdlsBasculesModeSite"] == [
            {
                "id": str(pdl.id),
                "distribution": [{"siteId": str(site_b.id), "percentage": 30}],
            }
        ]
        assert await self._rows(integration_db_session, pdl.id) == {
            (site_b.id, None, 30)
        }

    async def test_partial_failure_unknown_and_forbidden_ids(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN two sites of an OP where the user is editor, an unknown id and
        a site of an OP without any role
        WHEN all four are sent in one batch
        THEN the two allowed sites are deleted, the two others are reported as
        failures with the same message as the unit route, in request order."""
        op_ok = await self._op_with_editor(integration_db_session, new_user, "OP OK")
        op_forbidden = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Forbidden"
        )
        s1 = await SiteFactory.create(session=integration_db_session, op=op_ok)
        s2 = await SiteFactory.create(session=integration_db_session, op=op_ok)
        s3 = await SiteFactory.create(session=integration_db_session, op=op_forbidden)
        unknown_id = uuid4()
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            self.URL,
            json={"siteIds": [str(s1.id), str(unknown_id), str(s3.id), str(s2.id)]},
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 4
        assert body["sitesSupprimes"] == 2
        assert body["sitesEnEchec"] == 2
        assert body["sitesSupprimes"] + body["sitesEnEchec"] == len(body["resultats"])
        assert [(r["siteId"], r["statut"]) for r in body["resultats"]] == [
            (str(s1.id), "success"),
            (str(unknown_id), "failure"),
            (str(s3.id), "failure"),
            (str(s2.id), "success"),
        ]
        for failed in (body["resultats"][1], body["resultats"][2]):
            assert failed["raison"] == "Ressource introuvable."
            assert failed["pdlsDissocies"] == []
            assert failed["pdlsBasculesModeSite"] == []
            assert failed["pdlsOrphelins"] == []
        assert body["resultats"][0]["raison"] is None

        assert await self._site_exists(integration_db_session, s1.id) is False
        assert await self._site_exists(integration_db_session, s2.id) is False
        assert await self._site_exists(integration_db_session, s3.id) is True

    async def test_duplicate_ids_deduplicated(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await self._op_with_editor(integration_db_session, new_user, "OP Dup")
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            self.URL, json={"siteIds": [str(site.id), str(site.id)]}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 1
        assert body["sitesSupprimes"] == 1
        assert len(body["resultats"]) == 1
        assert await self._site_exists(integration_db_session, site.id) is False

    async def test_empty_list_returns_422(self, authenticated_async_client):
        response = await authenticated_async_client.post(self.URL, json={"siteIds": []})
        assert response.status_code == 422

    async def test_more_than_max_ids_returns_422(self, authenticated_async_client):
        ids = [str(uuid4()) for _ in range(SITE_BATCH_DELETE_MAX_SITES + 1)]
        response = await authenticated_async_client.post(
            self.URL, json={"siteIds": ids}
        )
        assert response.status_code == 422

    async def test_exactly_max_ids_is_accepted(self, authenticated_async_client):
        ids = [str(uuid4()) for _ in range(SITE_BATCH_DELETE_MAX_SITES)]
        response = await authenticated_async_client.post(
            self.URL, json={"siteIds": ids}
        )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == SITE_BATCH_DELETE_MAX_SITES
        assert body["sitesEnEchec"] == SITE_BATCH_DELETE_MAX_SITES

    async def test_unexpected_error_rolls_back_and_continues(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN delete_site fails unexpectedly on the first site
        WHEN both are sent in one batch
        THEN the first is reported as failure and still exists, the second
        is deleted anyway."""
        op = await self._op_with_editor(integration_db_session, new_user, "OP Boom")
        s1 = await SiteFactory.create(session=integration_db_session, op=op)
        s2 = await SiteFactory.create(session=integration_db_session, op=op)
        await integration_db_session.commit()
        # The service rollback expires every object of the shared test session:
        # keep plain ids so nothing is lazy-loaded afterwards.
        s1_id, s2_id = s1.id, s2.id

        real_delete_site = site_service.delete_site

        async def flaky_delete_site(db, site_id, delete_pdl_ids=None):
            if site_id == s1_id:
                raise RuntimeError("boom")
            return await real_delete_site(db, site_id, delete_pdl_ids=delete_pdl_ids)

        with patch.object(site_service, "delete_site", side_effect=flaky_delete_site):
            response = await authenticated_async_client.post(
                self.URL, json={"siteIds": [str(s1_id), str(s2_id)]}
            )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["sitesSupprimes"] == 1
        assert body["sitesEnEchec"] == 1
        failed, ok = body["resultats"]
        assert failed["statut"] == "failure"
        assert failed["raison"] == (
            "Une erreur inattendue est survenue lors de la suppression du site."
        )
        assert ok["statut"] == "success"
        assert await self._site_exists(integration_db_session, s1_id) is True
        assert await self._site_exists(integration_db_session, s2_id) is False


class TestSiteSurfaceTotaleCalculation:
    """
    Test surface_totale and surfaces_manquantes stored columns with recompute business rules:
    - No batiments, no fallback → surface_totale=0, surfaces_manquantes=NULL
    - All batiments have surface → surface_totale=SUM, surfaces_manquantes=0
    - Some batiments have NULL surface → surface_totale=SUM(non-null), surfaces_manquantes=count(NULL)
    - All batiments have NULL surface, no fallback → surface_totale=NULL, surfaces_manquantes=count(batiments)
    - No batiment surface (no batiments OR all NULL) + site fallback set → surface_totale=fallback
    """

    async def test_surface_totale_all_buildings_have_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with 3 buildings, all with surfaces
        WHEN: Querying the site
        THEN: surface_totale should be the sum of all surfaces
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
            nom="Site Test",
        )

        # Create 3 buildings with surfaces: 100, 50, 75
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment A",
            surface_plancher=100.0,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment B",
            surface_plancher=50.0,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment C",
            surface_plancher=75.0,
        )

        # Recompute stored surface_totale: 100 + 50 + 75 = 225
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 225.0
        assert site.surfaces_manquantes == 0

    async def test_surface_totale_one_building_without_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with 3 buildings, one has NULL surface
        WHEN: Querying the site
        THEN: surface_totale = sum of known surfaces (NULL ignored)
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
            nom="Site Test",
        )

        # Create 3 buildings: 100, 50, NULL
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment A",
            surface_plancher=100.0,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment B",
            surface_plancher=50.0,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment C",
            surface_plancher=None,  # NULL surface
        )

        # Recompute stored surface_totale: 100 + 50 = 150 (NULL ignored)
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 150.0
        assert site.surfaces_manquantes == 1

    async def test_surface_totale_no_buildings(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with no buildings
        WHEN: Querying the site
        THEN: surface_totale = 0, surfaces_manquantes = NULL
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
            nom="Site Test",
        )

        # No batiments → surface_totale = 0, surfaces_manquantes = NULL
        await integration_db_session.refresh(site)
        assert site.surface_totale == 0
        assert site.surfaces_manquantes is None

    async def test_surface_totale_all_buildings_null_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with 2 buildings, both with NULL surface_plancher
        WHEN: Querying the site
        THEN: surface_totale = NULL, surfaces_manquantes = 2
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
            nom="Site Test",
        )

        # Create 2 buildings with NULL surface
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment A",
            surface_plancher=None,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment B",
            surface_plancher=None,
        )

        # Recompute: all surfaces NULL → surface_totale = NULL, surfaces_manquantes = 2
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale is None
        assert site.surfaces_manquantes == 2

    async def test_surface_totale_fallback_when_all_buildings_null_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with 2 buildings (NULL surfaces) and a site fallback surface
        WHEN: Recomputing surface_totale
        THEN: surface_totale = fallback value, surfaces_manquantes = 2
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
            nom="Site Test",
            surface_plancher=5000.0,
        )

        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment A",
            surface_plancher=None,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment B",
            surface_plancher=None,
        )

        # Fallback kicks in: all surfaces NULL → surface_totale = 5000
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 5000.0
        assert site.surfaces_manquantes == 2

    async def test_surface_totale_fallback_when_no_buildings(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with no buildings but a site fallback surface
        WHEN: Recomputing surface_totale
        THEN: surface_totale = fallback value, surfaces_manquantes = NULL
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
            nom="Site Test",
            surface_plancher=3000.0,
        )

        # No batiments but fallback set → surface_totale = 3000
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 3000.0
        assert site.surfaces_manquantes is None

    async def test_surface_totale_fallback_ignored_when_buildings_have_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with buildings having surfaces AND a site fallback surface
        WHEN: Recomputing surface_totale
        THEN: surface_totale = SUM of building surfaces (fallback ignored)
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
            nom="Site Test",
            surface_plancher=9999.0,
        )

        # One building with a surface, one without
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment A",
            surface_plancher=100.0,
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Bâtiment B",
            surface_plancher=None,
        )

        # At least one surface → SUM (100), fallback ignored
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 100.0
        assert site.surfaces_manquantes == 1

    async def test_surface_totale_no_fallback_no_buildings_stays_zero(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """
        GIVEN: Site with no buildings and no fallback (backward compat)
        WHEN: Recomputing surface_totale
        THEN: surface_totale = 0, surfaces_manquantes = NULL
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
            nom="Site Test",
        )

        # No batiments, no fallback → surface_totale = 0 (unchanged behaviour)
        await recompute_total_site_surface(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert site.surface_totale == 0
        assert site.surfaces_manquantes is None


def _square_wkb(x0: float, y0: float, x1: float, y1: float) -> WKBElement:
    """Axis-aligned square MultiPolygon as a SRID-4326 WKBElement."""
    return from_shape(
        MultiPolygon([Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])]),
        srid=SRID_WGS_84,
    )


async def _op_with_role(session, new_user, role=RoleEnum.editor, nom="OP Parcelles"):
    op = await OrganismePublicFactory.create(session=session, nom=nom)
    _ = await UserRoleFactory.create(
        session=session, organisme_public=op, user=new_user, role=role
    )
    return op


class TestSiteParcellesImpact:
    """GET /sites/{id}/parcelles/impact: dry-run of a parcelles PATCH.

    The autouse referentiel stub resolves every reference to the unit square
    (0,0)-(1,1), so the previsional emprise is always that square.
    """

    async def test_impact_diff_and_emprise_without_any_write(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        for ref in ("A", "B"):
            await SiteParcelleFactory.create(
                session=integration_db_session, site=site, reference_cadastrale=ref
            )

        with record_sql_statements(integration_engine) as executed:
            response = await authenticated_async_client.get(
                build_api_url(f"sites/{site.id!s}/parcelles/impact"),
                params={"parcelles": ["B", "C", "C"]},
            )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["parcellesRetirees"] == ["A"]
        assert data["parcellesAjoutees"] == ["C"]
        # unary_union may re-order the ring vertices: compare geometries
        assert data["emprisePrevisionnelle"]["type"] == "MultiPolygon"
        assert shapely_shape(data["emprisePrevisionnelle"]).equals(
            to_shape(DEFAULT_PARCELLE_EMPRISE_WKB)
        )
        assert data["batiments"] == []
        assert data["avertissements"] == []
        assert not any(is_write_statement(s) for s in executed)

    async def test_impact_identical_list_reordered_has_no_diff(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        for ref in ("A", "B"):
            await SiteParcelleFactory.create(
                session=integration_db_session, site=site, reference_cadastrale=ref
            )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact"),
            params={"parcelles": ["B", "A"]},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["parcellesRetirees"] == []
        assert data["parcellesAjoutees"] == []

    async def test_impact_lists_batiments_not_covered_with_their_pdls(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN buildings fully covered / partially covered / disjoint / without
        emprise, and PDLs attached in batiments mode (one multi-site) or in
        sites mode
        WHEN the impact is requested
        THEN only the partial and disjoint buildings are listed, each with its
        batiments-mode PDLs and the right multiSite flag."""
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        other_site = await SiteFactory.create(session=integration_db_session, op=op)
        await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="A"
        )
        covered = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Couvert",
            emprise=_square_wkb(0.2, 0.2, 0.4, 0.4),
        )
        partial = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Partiel",
            emprise=_square_wkb(0.8, 0.8, 1.2, 1.2),
        )
        disjoint = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Dehors"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session, site=site, nom="Sans emprise", emprise=None
        )
        other_bat = await BatimentFactory.create(
            session=integration_db_session, site=other_site
        )
        pdl_multi = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_MULTI",
            unit="kwh",
        )
        pdl_mono = await PDLFactory.create(
            session=integration_db_session, op=op, pdl_identifier="PDL_MONO", unit="kwh"
        )
        pdl_sites = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_SITES",
            unit="kwh",
        )
        pdl_covered = await PDLFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="PDL_COVERED",
            unit="kwh",
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl_multi,
            batiment=partial,
            percentage=40,
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl_multi,
            batiment=other_bat,
            percentage=60,
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl_mono,
            batiment=disjoint,
            percentage=100,
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_sites, site=site, percentage=100
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session,
            pdl=pdl_covered,
            batiment=covered,
            percentage=100,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact"),
            params={"parcelles": ["A"]},
        )

        assert response.status_code == 200, response.content
        batiments = {b["nom"]: b for b in response.json()["batiments"]}
        assert set(batiments) == {"Partiel", "Dehors"}
        assert batiments["Partiel"]["id"] == str(partial.id)
        assert batiments["Partiel"]["intersection"] == "partielle"
        assert batiments["Partiel"]["pdls"] == [
            {
                "id": str(pdl_multi.id),
                "pdlIdentifier": "PDL_MULTI",
                "percentage": 40,
                "multiSite": True,
            }
        ]
        assert batiments["Dehors"]["intersection"] == "aucune"
        assert batiments["Dehors"]["pdls"] == [
            {
                "id": str(pdl_mono.id),
                "pdlIdentifier": "PDL_MONO",
                "percentage": 100,
                "multiSite": False,
            }
        ]

    async def test_impact_warns_when_added_reference_exists_on_same_op_site(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        other_op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Autre OP"
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)
        sibling = await SiteFactory.create(session=integration_db_session, op=op)
        foreign = await SiteFactory.create(session=integration_db_session, op=other_op)
        await SiteParcelleFactory.create(
            session=integration_db_session, site=site, reference_cadastrale="KEPT"
        )
        # KEPT also exists on the sibling: not an added reference -> no warning
        await SiteParcelleFactory.create(
            session=integration_db_session, site=sibling, reference_cadastrale="KEPT"
        )
        await SiteParcelleFactory.create(
            session=integration_db_session, site=sibling, reference_cadastrale="DUP"
        )
        # Same reference on another OP: never reported
        await SiteParcelleFactory.create(
            session=integration_db_session, site=foreign, reference_cadastrale="DUP"
        )
        await SiteParcelleFactory.create(
            session=integration_db_session, site=foreign, reference_cadastrale="FOREIGN"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact"),
            params={"parcelles": ["KEPT", "DUP", "FOREIGN"]},
        )

        assert response.status_code == 200, response.content
        assert response.json()["avertissements"] == [
            {
                "code": "parcelle_deja_rattachee",
                "referenceCadastrale": "DUP",
                "siteIds": [str(sibling.id)],
            }
        ]

    async def test_impact_unknown_reference_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        async def fake_fetch(references, *, session=None):
            return ParcelleEmprisesResult(
                emprises={}, known_refs=set(), failed_refs=set()
            )

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"sites/{site.id!s}/parcelles/impact"),
                params={"parcelles": ["UNKNOWN"]},
            )

        assert response.status_code == 422, response.content
        assert response.json()["name"] == "ParcelleNotFoundError"

    async def test_impact_referentiel_failure_returns_503(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        async def fake_fetch(references, *, session=None):
            raise ReferentielUnavailableError("fetch_parcelle")

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"sites/{site.id!s}/parcelles/impact"),
                params={"parcelles": ["A"]},
            )

        assert response.status_code == 503, response.content

    async def test_impact_rejects_missing_parcelles(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact")
        )
        assert response.status_code == 422

    async def test_impact_allowed_for_reader(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user, role=RoleEnum.reader)
        site = await SiteFactory.create(session=integration_db_session, op=op)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact"),
            params={"parcelles": ["A"]},
        )

        assert response.status_code == 200, response.content

    async def test_impact_other_op_returns_404(
        self, authenticated_async_client, integration_db_session
    ):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP sans role"
        )
        site = await SiteFactory.create(session=integration_db_session, op=op)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}/parcelles/impact"),
            params={"parcelles": ["A"]},
        )

        assert response.status_code == 404


class TestUpdateSiteParcellesReset:
    """PATCH /sites/{id} with parcelles: verification reset and import buffer."""

    async def test_changed_parcelle_set_resets_verifie_and_keeps_import(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            est_verifie=True,
            parcelles_import="A\nB",
        )
        for ref in ("A", "B"):
            await SiteParcelleFactory.create(
                session=integration_db_session, site=site, reference_cadastrale=ref
            )
        await recompute_site_computed_fields(integration_db_session, site.id)
        await integration_db_session.commit()
        await integration_db_session.refresh(site)
        assert (
            site.est_verifie is True
        )  # complete site: verification survives recompute

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"parcelles": ["B", "C", "C"]},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["estVerifie"] is False
        assert data["parcellesImport"] == "A\nB"
        assert {p["referenceCadastrale"] for p in data["parcelles"]} == {"B", "C"}
        rows = (
            (
                await integration_db_session.execute(
                    select(SiteParcelle.reference_cadastrale).where(
                        SiteParcelle.site_id == site.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(rows) == ["B", "C"]

    async def test_same_parcelle_set_keeps_verifie_and_import(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            est_verifie=True,
            parcelles_import="A\nB",
        )
        for ref in ("A", "B"):
            await SiteParcelleFactory.create(
                session=integration_db_session, site=site, reference_cadastrale=ref
            )
        await recompute_site_computed_fields(integration_db_session, site.id)
        await integration_db_session.commit()

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"parcelles": ["B", "A", "A"]},
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["estVerifie"] is True
        assert data["parcellesImport"] == "A\nB"
        assert {p["referenceCadastrale"] for p in data["parcelles"]} == {"A", "B"}


_SQUARE_GEOJSON = {
    "type": "MultiPolygon",
    "coordinates": [[[[0.2, 0.2], [0.4, 0.2], [0.4, 0.4], [0.2, 0.4], [0.2, 0.2]]]],
}


async def _rnb_ids(session, batiment_id) -> set[str]:
    rows = await session.execute(
        select(BatimentRNB.rnb_id).where(BatimentRNB.batiment_id == batiment_id)
    )
    return set(rows.scalars().all())


async def _distribution_rows(session, pdl_id):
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


async def _count_rows(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


async def _verified_site_with_batiments(session, op, nb_batiments=1, **site_kwargs):
    """A complete, verified site with ``nb_batiments`` complete batiments
    (each carrying one RNB), so ``est_verifie`` survives the recompute."""
    site = await SiteFactory.create(
        session=session, op=op, est_verifie=True, **site_kwargs
    )
    await SiteParcelleFactory.create(
        session=session, site=site, reference_cadastrale="P"
    )
    batiments = []
    for i in range(nb_batiments):
        batiment = await BatimentFactory.create(
            session=session, site=site, nom=f"Bâtiment {i + 1}"
        )
        await BatimentRNBFactory.create(
            session=session, batiment=batiment, rnb_id=f"RNB-{i + 1}"
        )
        batiments.append(batiment)
    await recompute_site_computed_fields(session, site.id)
    await session.commit()
    await session.refresh(site)
    assert site.est_verifie is True
    return site, batiments


class TestUpdateSiteBatiments:
    """PATCH /sites/{id} with the ``batiments`` target list (IS-1847)."""

    async def test_mix_create_update_delete_in_one_call(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a verified site with two batiments
        WHEN the target list updates the first (new RNBs), creates a third and
        omits the second
        THEN the three operations are applied, the outcome is reported,
        est_verifie is reset and the following GET reflects the fresh RNBs."""
        op = await _op_with_role(integration_db_session, new_user)
        site, (b_keep, b_del) = await _verified_site_with_batiments(
            integration_db_session, op, nb_batiments=2
        )
        adresse = await AdresseFactory.create(session=integration_db_session)

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={
                "batiments": [
                    {
                        "id": str(b_keep.id),
                        "nom": "Bâtiment renommé",
                        "emprise": _SQUARE_GEOJSON,
                        "rnbs": ["NEW-1", "NEW-2", "NEW-2"],
                    },
                    {
                        "nom": "Bâtiment créé",
                        "usagePrincipal": "ecole",
                        "surfacePlancher": 250.0,
                        "estChauffeRefroidi": True,
                        "adressePrincipale": adresse.cle_interop_ban,
                        "emprise": _SQUARE_GEOJSON,
                        "rnbs": ["RNB-C"],
                        "hpe": {
                            "niveauHpe": "atteint",
                            "dateAtteinteHpe": "2025-01-10",
                        },
                    },
                ]
            },
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["estVerifie"] is False
        outcome = data["batimentsReconfiguration"]
        assert len(outcome["batimentsCrees"]) == 1
        assert outcome["batimentsModifies"] == [str(b_keep.id)]
        assert outcome["batimentsSupprimes"] == [
            {
                "id": str(b_del.id),
                "nom": "Bâtiment 2",
                "pdlsDissocies": [],
                "pdlsBasculesModeSite": [],
                "pdlsOrphelins": [],
            }
        ]
        created_id = outcome["batimentsCrees"][0]

        # DB state
        assert not (
            await integration_db_session.execute(
                select(exists(Batiment).where(Batiment.id == b_del.id))
            )
        ).scalar()
        assert await _rnb_ids(integration_db_session, b_keep.id) == {"NEW-1", "NEW-2"}
        assert await _rnb_ids(integration_db_session, created_id) == {"RNB-C"}
        created = await integration_db_session.get(Batiment, created_id)
        assert created.site_id == site.id
        assert created.niveau_hpe == "atteint"
        assert str(created.date_atteinte_hpe) == "2025-01-10"

        # The detailed read right after sees the fresh RNBs and surfaces
        detail = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}")
        )
        assert detail.status_code == 200
        batiments = {b["nom"]: b for b in detail.json()["batiments"]}
        assert set(batiments) == {"Bâtiment renommé", "Bâtiment créé"}
        assert {r["rnbId"] for r in batiments["Bâtiment renommé"]["rnbs"]} == {
            "NEW-1",
            "NEW-2",
        }
        assert detail.json()["surfaceTotale"] == 350.0
        assert detail.json()["estIncomplet"] is False

    async def test_pdl_rules_on_removed_batiments(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN site A (b1, b2, b3) and site B (b4) with PDLs covering every
        dissociation case
        WHEN the target list keeps only b2
        THEN b1 and b3 are deleted, their PDLs follow the IS-1846 rules, no
        PDL nor consommation is deleted, and the outcome is reported per
        batiment."""
        op = await _op_with_role(integration_db_session, new_user)
        site_a = await SiteFactory.create(session=integration_db_session, op=op)
        site_b = await SiteFactory.create(session=integration_db_session, op=op)
        b1 = await BatimentFactory.create(
            session=integration_db_session, site=site_a, nom="B1"
        )
        b2 = await BatimentFactory.create(
            session=integration_db_session, site=site_a, nom="B2"
        )
        b3 = await BatimentFactory.create(
            session=integration_db_session, site=site_a, nom="B3"
        )
        b4 = await BatimentFactory.create(
            session=integration_db_session, site=site_b, nom="B4"
        )

        def _pdl(identifier):
            return PDLFactory.create(
                session=integration_db_session,
                op=op,
                pdl_identifier=identifier,
                unit="kWh",
            )

        pdl_case1 = await _pdl("PDL_CASE1")
        pdl_orphan = await _pdl("PDL_ORPHAN")
        pdl_sites = await _pdl("PDL_SITES")
        pdl_case3 = await _pdl("PDL_CASE3")
        pdl_two = await _pdl("PDL_TWO")
        for pdl, bat, pct in (
            (pdl_case1, b1, 40),
            (pdl_case1, b2, 60),
            (pdl_orphan, b1, 100),
            (pdl_case3, b1, 40),
            (pdl_case3, b2, 30),
            (pdl_case3, b4, 30),
            (pdl_two, b1, 50),
            (pdl_two, b3, 50),
        ):
            await DistributionPDLBatimentsFactory.create(
                session=integration_db_session, pdl=pdl, batiment=bat, percentage=pct
            )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl_sites, site=site_a, percentage=100
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session, pdl=pdl_orphan, annee=2025, mois=1
        )
        pdls_before = await _count_rows(integration_db_session, PDL)
        consos_before = await _count_rows(integration_db_session, ConsommationPDL)

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_a.id!s}"),
            json={"batiments": [{"id": str(b2.id)}]},
        )

        assert response.status_code == 200, response.content
        outcome = response.json()["batimentsReconfiguration"]
        assert outcome["batimentsCrees"] == []
        assert outcome["batimentsModifies"] == []
        supprimes = {s["nom"]: s for s in outcome["batimentsSupprimes"]}
        assert set(supprimes) == {"B1", "B3"}
        assert set(supprimes["B1"]["pdlsDissocies"]) == {
            str(pdl_case1.id),
            str(pdl_orphan.id),
            str(pdl_two.id),
        }
        assert set(supprimes["B1"]["pdlsOrphelins"]) == {
            str(pdl_orphan.id),
            str(pdl_two.id),
        }
        (bascule,) = supprimes["B1"]["pdlsBasculesModeSite"]
        assert bascule["id"] == str(pdl_case3.id)
        assert {(d["siteId"], d["percentage"]) for d in bascule["distribution"]} == {
            (str(site_a.id), 70),
            (str(site_b.id), 30),
        }
        # The PDL shared by the two removed batiments is reported under both
        assert supprimes["B3"]["pdlsDissocies"] == [str(pdl_two.id)]
        assert supprimes["B3"]["pdlsOrphelins"] == [str(pdl_two.id)]
        assert supprimes["B3"]["pdlsBasculesModeSite"] == []

        # DB: rows per rule, nothing deleted beyond the batiments
        assert await _distribution_rows(integration_db_session, pdl_case1.id) == {
            (site_a.id, b2.id, 60)
        }
        assert await _distribution_rows(integration_db_session, pdl_orphan.id) == set()
        assert await _distribution_rows(integration_db_session, pdl_two.id) == set()
        assert await _distribution_rows(integration_db_session, pdl_sites.id) == {
            (site_a.id, None, 100)
        }
        assert await _distribution_rows(integration_db_session, pdl_case3.id) == {
            (site_a.id, None, 70),
            (site_b.id, None, 30),
        }
        assert await _count_rows(integration_db_session, PDL) == pdls_before
        assert (
            await _count_rows(integration_db_session, ConsommationPDL) == consos_before
        )
        remaining = (
            (
                await integration_db_session.execute(
                    select(Batiment.id).where(Batiment.site_id == site_a.id)
                )
            )
            .scalars()
            .all()
        )
        assert remaining == [b2.id]

    async def test_foreign_or_unknown_id_returns_422_without_any_write(
        self,
        authenticated_async_client,
        integration_db_session,
        integration_engine,
        new_user,
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site, _ = await _verified_site_with_batiments(integration_db_session, op)
        other_site = await SiteFactory.create(session=integration_db_session, op=op)
        other_bat = await BatimentFactory.create(
            session=integration_db_session, site=other_site
        )
        # The service rollback expires the shared session: capture ids first
        site_id, other_bat_id = site.id, other_bat.id

        for bad_id in (str(other_bat_id), str(uuid4())):
            with record_sql_statements(integration_engine) as executed:
                response = await authenticated_async_client.patch(
                    build_api_url(f"sites/{site_id!s}"),
                    json={"batiments": [{"id": bad_id, "nom": "x"}]},
                )
            assert response.status_code == 422, response.content
            assert response.json()["name"] == "BatimentNotOnSiteError"
            assert not any(is_write_statement(s) for s in executed)

        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_duplicate_ids_or_null_list_return_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site, (batiment,) = await _verified_site_with_batiments(
            integration_db_session, op
        )
        # Read the ids before the requests: a 422 raised by the service rolls
        # the session back and expires the loaded instances.
        site_id, batiment_id = site.id, batiment.id

        duplicated = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id!s}"),
            json={"batiments": [{"id": str(batiment_id)}, {"id": str(batiment_id)}]},
        )
        assert duplicated.status_code == 422, duplicated.content
        assert duplicated.json()["name"] == "DuplicateBatimentIdError"
        assert duplicated.json()["detail"][0]["type"] == (
            "value_error.duplicate_batiment_id"
        )
        assert duplicated.json()["detail"][0]["loc"] == ["body", "batiments", 1, "id"]

        null_list = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id!s}"), json={"batiments": None}
        )
        assert null_list.status_code == 422, null_list.content
        assert null_list.json()["detail"][0]["type"] == "value_error.none_forbidden"
        assert null_list.json()["detail"][0]["loc"] == ["body", "batiments"]

        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_empty_list_removes_every_batiment(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site, batiments = await _verified_site_with_batiments(
            integration_db_session, op, nb_batiments=2
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"), json={"batiments": []}
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["estVerifie"] is False
        assert data["surfaceTotale"] == 0
        assert {
            b["id"] for b in data["batimentsReconfiguration"]["batimentsSupprimes"]
        } == {str(b.id) for b in batiments}
        count = await integration_db_session.scalar(
            select(func.count())
            .select_from(Batiment)
            .where(Batiment.site_id == site.id)
        )
        assert count == 0

    async def test_omitted_field_keeps_batiments_and_verification(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site, (batiment,) = await _verified_site_with_batiments(
            integration_db_session, op
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"), json={"nom": "Nouveau nom"}
        )

        assert response.status_code == 200, response.content
        data = response.json()
        assert data["nom"] == "Nouveau nom"
        assert data["estVerifie"] is True
        assert data["batimentsReconfiguration"] is None
        assert await _rnb_ids(integration_db_session, batiment.id) == {"RNB-1"}

    async def test_verification_reset_only_on_effective_structural_change(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """A plain field change keeps ``est_verifie``; resending the same RNBs and
        emprise changes nothing; a new RNB set resets the verification."""
        op = await _op_with_role(integration_db_session, new_user)
        site, (batiment,) = await _verified_site_with_batiments(
            integration_db_session, op
        )
        current_emprise = (
            await authenticated_async_client.get(build_api_url(f"sites/{site.id!s}"))
        ).json()["batiments"][0]["emprise"]

        renamed = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={"batiments": [{"id": str(batiment.id), "nom": "Renommé"}]},
        )
        assert renamed.status_code == 200, renamed.content
        assert renamed.json()["estVerifie"] is True
        assert renamed.json()["batimentsReconfiguration"]["batimentsModifies"] == [
            str(batiment.id)
        ]

        same = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={
                "batiments": [
                    {
                        "id": str(batiment.id),
                        "emprise": current_emprise,
                        "rnbs": ["RNB-1", "RNB-1"],
                    }
                ]
            },
        )
        assert same.status_code == 200, same.content
        assert same.json()["estVerifie"] is True
        assert same.json()["batimentsReconfiguration"]["batimentsModifies"] == []

        new_rnbs = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={
                "batiments": [
                    {
                        "id": str(batiment.id),
                        "emprise": current_emprise,
                        "rnbs": ["RNB-9"],
                    }
                ]
            },
        )
        assert new_rnbs.status_code == 200, new_rnbs.content
        assert new_rnbs.json()["estVerifie"] is False
        assert await _rnb_ids(integration_db_session, batiment.id) == {"RNB-9"}

    async def test_referentiel_failure_leaves_batiments_untouched(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """Parcelles and batiments in the same payload: a 503 on the parcelle
        referentiel rolls everything back, batiments included."""
        op = await _op_with_role(integration_db_session, new_user)
        site, (batiment,) = await _verified_site_with_batiments(
            integration_db_session, op
        )
        site_id, batiment_id = site.id, batiment.id

        async def fake_fetch(references, *, session=None):
            raise ReferentielUnavailableError("fetch_parcelle")

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json={
                    "parcelles": ["NEW_PARCELLE"],
                    "batiments": [
                        {
                            "nom": "Jamais créé",
                            "emprise": _SQUARE_GEOJSON,
                            "rnbs": ["RNB-X"],
                        }
                    ],
                },
            )

        assert response.status_code == 503, response.content
        remaining = (
            (
                await integration_db_session.execute(
                    select(Batiment.id).where(Batiment.site_id == site_id)
                )
            )
            .scalars()
            .all()
        )
        assert remaining == [batiment_id]
        await integration_db_session.refresh(site)
        assert site.est_verifie is True

    async def test_unknown_siren_on_created_batiment_writes_nothing(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        op = await _op_with_role(integration_db_session, new_user)
        site, (batiment,) = await _verified_site_with_batiments(
            integration_db_session, op
        )
        site_id, batiment_id = site.id, batiment.id

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=None),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site.id!s}"),
                json={
                    "batiments": [
                        {
                            "nom": "Jamais créé",
                            "sirenOccupant": "999999998",
                            "emprise": _SQUARE_GEOJSON,
                            "rnbs": ["RNB-X"],
                        }
                    ]
                },
            )

        assert response.status_code == 422, response.content
        assert response.json()["name"] == "SirenNotFoundError"
        remaining = (
            (
                await integration_db_session.execute(
                    select(Batiment.id).where(Batiment.site_id == site_id)
                )
            )
            .scalars()
            .all()
        )
        assert remaining == [batiment_id]

    async def test_siren_change_is_reflected_in_the_next_site_read(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a batiment whose owner SIREN resolves to an OP
        WHEN the PATCH /sites/{id} target list changes that SIREN
        THEN the next GET /sites/{id} exposes the new raison sociale

        Couvre le parcours d'édition inline (reconfiguration) de bout en bout, en
        HTTP ; la cohérence dans une même session est couverte par
        ``tests/integration/services/test_batiment_raison_sociale.py``."""
        op = await _op_with_role(integration_db_session, new_user)
        site = await SiteFactory.create(session=integration_db_session, op=op)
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
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id!s}"),
            json={
                "batiments": [
                    {"id": str(batiment.id), "sirenProprietaire": "222222222"}
                ]
            },
        )

        assert response.status_code == 200, response.content
        assert response.json()["batimentsReconfiguration"]["batimentsModifies"] == [
            str(batiment.id)
        ]

        detail = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id!s}")
        )
        assert detail.status_code == 200
        (item,) = detail.json()["batiments"]
        assert item["sirenProprietaire"] == "222222222"
        assert item["raisonSocialeProprietaire"] == "Nouvelle Commune"
