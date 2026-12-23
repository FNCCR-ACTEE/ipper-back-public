"""Integration tests for site import endpoint."""

import io
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import RoleEnum
from app.models.batiment import Batiment
from app.models.consommation_eau import ConsommationEau
from app.models.pdl import PDL, DistributionPDL, PDLEau, PDLElectricite
from app.models.site import Site
from app.models.user_role import UserRole
from app.services import referentiel_repository
from app.services.referentiel import ParcelleEmprisesResult

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.utils import build_api_url


@pytest.fixture
async def admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Promote the already-authenticated user to ipper_admin global role."""
    admin_role = UserRole(
        user_id=user_token["user"].id,
        role=RoleEnum.ipper_admin,
        op_id=None,
    )
    integration_db_session.add(admin_role)
    await integration_db_session.commit()
    return authenticated_async_client


def _patch_parcelle_referentiel(known_refs=frozenset(), failed_refs=frozenset()):
    """Patch the import-time parcelle fetch to control referentiel answers.

    References listed in ``known_refs`` are reported as known to the
    referentiel (without geometry), those in ``failed_refs`` as belonging
    to a failed API chunk; everything else is unknown.
    """

    async def fake_fetch(references, *, session=None):
        refs = set(references)
        return ParcelleEmprisesResult(
            emprises={},
            known_refs=refs & set(known_refs),
            failed_refs=refs & set(failed_refs),
        )

    return patch(
        "app.services.site_import.fetch_parcelles_emprises_batch",
        side_effect=fake_fetch,
    )


@pytest.mark.asyncio
class TestSiteImport:
    """Tests for POST /sites/import endpoint."""

    async def test_import_csv_with_single_site_and_batiment(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP exists in DB and an adresse exists
        WHEN: POST /sites/import with a CSV containing that OP
        THEN: Site and batiment are created, response has correct stats, and
        the climatic refresh of the site is queued once the import is committed
        """
        # Records whether the site is already visible from another session
        # (i.e. committed) when its climatic refresh is queued.
        queued_after_commit: list[bool] = []

        async def _record(site_id, *, relocate=True):
            site = await integration_db_session.get(Site, site_id)
            queued_after_commit.append(site is not None)
            return True

        # Create OP
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Import", id="123456789"
        )

        # Create adresse that will be referenced in the CSV
        await AdresseFactory.create(
            session=integration_db_session,
            cle_interop_ban="75056_BAN_00001",
        )

        await integration_db_session.commit()

        # Build CSV content using new format (BDNB-enriched columns)
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "usage_principal;annee_construction;surface_plancher;"
            "est_chauffe_refroidi;est_occupation_totale;niveau_hpe;"
            "ban_result_id_resolved;site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;rnb_id_retenu;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment A;123456789;École Test Import;SRC_001;"
            "ecole;1985;1200.5;TRUE;TRUE;atteint;"
            "75056_BAN_00001;1 Rue de la Mairie;75001;Paris;"
            "1 Rue de la Mairie;75001;RNB_IMPORT_001;RNB_RES_001;"
            "750010000AB0001;750010000AB0001_RESOLVED\n"
        )

        with (
            _patch_parcelle_referentiel(known_refs={"750010000AB0001_RESOLVED"}),
            patch(
                "app.services.site_import.queue_site_climat_refresh",
                AsyncMock(side_effect=_record),
            ),
        ):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        assert queued_after_commit == [True]
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1
        assert len(data["details"]) == 1
        assert data["details"][0]["opId"] == "123456789"
        assert data["details"][0]["sitesCrees"] == 1
        assert data["details"][0]["batimentsCrees"] == 1

        # Verify the site and batiment were created in DB
        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "123456789")
        )
        sites = site_result.scalars().all()
        assert len(sites) == 1
        assert sites[0].nom == "École Test Import"

        bat_result = await integration_db_session.execute(
            select(Batiment).where(Batiment.site_id == sites[0].id)
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].nom == "Bâtiment A"
        assert batiments[0].usage_principal == "ecole"
        assert batiments[0].annee_construction == 1985
        assert batiments[0].surface_plancher == 1200.5
        assert batiments[0].source_surface_plancher == "utilisateur"
        # The BDNB-enriched est_chauffe_refroidi column is ignored: the flag
        # is only ever set by the user-entered "Chauffé / refroidi"
        assert batiments[0].est_chauffe_refroidi is None
        assert batiments[0].est_occupation_totale is True
        assert batiments[0].niveau_hpe == "atteint"
        assert batiments[0].adresse_principale_id == "75056_BAN_00001"
        assert batiments[0].rnbs_import == "RNB_IMPORT_001"

        # Verify BatimentRNB was created
        from app.models.batiment import BatimentRNB

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiments[0].id)
        )
        rnbs = rnb_result.scalars().all()
        assert len(rnbs) == 1
        assert rnbs[0].rnb_id == "RNB_RES_001"

        # Verify SiteParcelle was created
        from app.models.site import SiteParcelle

        parcelle_result = await integration_db_session.execute(
            select(SiteParcelle).where(SiteParcelle.site_id == sites[0].id)
        )
        parcelles = parcelle_result.scalars().all()
        assert len(parcelles) == 1
        assert parcelles[0].reference_cadastrale == "750010000AB0001_RESOLVED"

    async def test_import_csv_with_input_fallback_fields(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP exists and a CSV with only input-level columns (INSERT rows
               with no BDNB enrichment)
        WHEN: POST /sites/import
        THEN: Input fallback columns are used for batiment fields
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Fallback", id="111222333"
        )
        await integration_db_session.commit()

        # Simulate INSERT rows: only input fields, no BDNB enrichment
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "Année de construction;Surface plancher (m²);Chauffé / refroidi;"
            "HPE;HPE — Réf. audit;"
            "HPE — Date audit;HPE — Date visée;HPE — Date atteinte;"
            "proprietaire_batiment;occupant;"
            "bdnb_adresse_cle_interop_ban\n"
            "Bâtiment Fallback;111222333;Site Fallback;SRC_FB;"
            "5 Rue Fallback;33000;Bordeaux;"
            "5 Rue Fallback;33000;RNB_FB_001;"
            "1990;750.0;TRUE;"
            "atteint;AUDIT_REF_001;"
            "2023-01-15;2025-01-01;2024-06-30;"
            "123456789;987654321;"
            "33063_0000_00005\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        # Verify DB
        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "111222333")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        b = batiments[0]
        assert b.nom == "Bâtiment Fallback"
        assert b.annee_construction == 1990
        assert b.surface_plancher == 750.0
        assert b.est_chauffe_refroidi is True
        assert b.niveau_hpe == "atteint"
        assert b.reference_audit == "AUDIT_REF_001"
        assert b.siren_proprietaire == "123456789"
        assert b.siren_occupant == "987654321"
        assert b.adresse_label_import == "5 Rue Fallback"
        assert b.code_postal_import == "33000"
        assert b.nom_commune_import == "Bordeaux"
        assert b.rnbs_import == "RNB_FB_001"

    async def test_import_csv_surface_plancher_rounded_to_two_decimals(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV row with surface_plancher = 1200.567 (more than 2 decimals)
        WHEN: POST /sites/import
        THEN: The stored surface_plancher is rounded to 1200.57
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Rounding", id="444555666"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "surface_plancher\n"
            "Bâtiment Arrondi;444555666;Site Arrondi;SRC_RND;"
            "9 Rue Arrondi;44000;Carquefou;"
            "9 Rue Arrondi;44000;RNB_RND_001;"
            "1200.567\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["batimentsCrees"] == 1

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "444555666")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].surface_plancher == 1200.57

    async def test_import_csv_source_surface_plancher_from_file(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with a source_surface_plancher column carrying a valid
               value ('URBS', case-insensitive) and an unrecognized one
        WHEN: POST /sites/import
        THEN: The valid value is stored normalized ('urbs'); the unrecognized
              one falls back to 'utilisateur'
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Source", id="555666777"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "surface_plancher;source_surface_plancher\n"
            "Bâtiment Data;555666777;Site Source A;SRC_SRC_A;"
            "1 Rue Source;44000;Carquefou;"
            "1 Rue Source;44000;RNB_SRC_001;"
            "100.0;URBS\n"
            "Bâtiment Agent;555666777;Site Source B;SRC_SRC_B;"
            "2 Rue Source;44000;Carquefou;"
            "2 Rue Source;44000;RNB_SRC_002;"
            "200.0;n'importe quoi\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        assert response.json()["batimentsCrees"] == 2

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "555666777")
        )
        sources = {b.nom: b.source_surface_plancher for b in bat_result.scalars()}
        assert sources == {
            "Bâtiment Data": "urbs",
            "Bâtiment Agent": "utilisateur",
        }

    async def test_import_csv_user_surface_column_overrides_file_source(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV where the agent typed a surface in "Surface plancher (m²)"
               while the enriched columns still carry surface_plancher=1000 and
               source_surface_plancher=urbs
        WHEN: POST /sites/import
        THEN: The agent's surface wins and the source follows it ('utilisateur'),
              so the stored source never mislabels a hand-typed value as urbs
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Override", id="666777888"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "Surface plancher (m²);surface_plancher;source_surface_plancher\n"
            "Bâtiment Corrige;666777888;Site Override;SRC_OVR_A;"
            "1 Rue Override;44000;Carquefou;"
            "1 Rue Override;44000;RNB_OVR_001;"
            "456.0;1000.0;urbs\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        assert response.json()["batimentsCrees"] == 1

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "666777888")
        )
        batiment = bat_result.scalars().one()
        assert batiment.surface_plancher == 456.0
        assert batiment.source_surface_plancher == "utilisateur"

    async def test_import_csv_without_surface_has_no_source(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV row with no surface at all, but a source_surface_plancher
               column carrying 'urbs'
        WHEN: POST /sites/import
        THEN: Both the surface and its source are stored empty, so a source
              never describes a surface that does not exist
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP No Surface", id="777888999"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "surface_plancher;source_surface_plancher\n"
            "Bâtiment Sans Surface;777888999;Site Sans Surface;SRC_NOSURF_A;"
            "1 Rue Sans Surface;44000;Carquefou;"
            "1 Rue Sans Surface;44000;RNB_NOSURF_001;"
            ";urbs\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        assert response.json()["batimentsCrees"] == 1

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "777888999")
        )
        batiment = bat_result.scalars().one()
        assert batiment.surface_plancher is None
        assert batiment.source_surface_plancher is None

    async def test_import_csv_unknown_typologie_defaults_to_autres_with_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV row with an unrecognized Typologie bâtiment ("carré")
        WHEN: POST /sites/import
        THEN: The batiment is stored with usage AUTRES and a warning is reported
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Usage", id="214400269"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "Typologie bâtiment\n"
            "Bâtiment Carré;214400269;Site Usage;SRC_USG;"
            "5 Rue Usage;44470;Carquefou;"
            "5 Rue Usage;44470;RNB_USG_001;"
            "carré\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["batimentsCrees"] == 1

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "214400269")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].usage_principal == "autres"

        usage_warnings = [
            w
            for w in data["details"][0]["avertissements"]
            if w["champ"] == "usage_principal"
        ]
        assert len(usage_warnings) == 1
        assert "carré" in usage_warnings[0]["message"]
        assert "autres" in usage_warnings[0]["message"]

    async def test_import_csv_missing_usage_defaults_to_autres_without_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV row with no usage information at all
        WHEN: POST /sites/import
        THEN: The batiment is stored with usage AUTRES and no usage warning
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP No Usage", id="555666777"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id\n"
            "Bâtiment Sans Usage;555666777;Site Sans Usage;SRC_NOUSG;"
            "7 Rue Sans Usage;44000;Nantes;"
            "7 Rue Sans Usage;44000;RNB_NOUSG_001\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["batimentsCrees"] == 1

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "555666777")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].usage_principal == "autres"

        usage_warnings = [
            w
            for w in data["details"][0]["avertissements"]
            if w["champ"] == "usage_principal"
        ]
        assert usage_warnings == []

    async def test_import_csv_user_fields_win_over_bdnb(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV row with both user-entered and BDNB-enriched columns filled
        WHEN: POST /sites/import
        THEN: The user-entered value takes priority over the BDNB-enriched one
              for every paired field
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Priority", id="999000111"
        )
        # Both the algo-resolved address and the enriched one are resolvable, to prove
        # ban_result_id_resolved wins even when adresse_principale_id could resolve too.
        await AdresseFactory.create(
            session=integration_db_session, cle_interop_ban="75056_BAN_RESULT"
        )
        await AdresseFactory.create(
            session=integration_db_session, cle_interop_ban="75056_BDNB_ADR"
        )
        await integration_db_session.commit()

        # Row with both user and BDNB columns filled — the user value must win
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            # BDNB-enriched (should be ignored when user column is present)
            "usage_principal;annee_construction;surface_plancher;est_chauffe_refroidi;"
            "niveau_hpe;reference_audit;"
            "siren_proprietaire;siren_occupant;est_occupation_totale;id_bdnb;"
            "adresse_principale_id;"
            # User-entered (should win)
            "Année de construction;Surface plancher (m²);Chauffé / refroidi;"
            "HPE;HPE — Réf. audit;"
            "proprietaire_batiment;occupant;"
            "ban_result_id_resolved\n"
            "Bâtiment Prio;999000111;Site Prio;SRC_PRIO;"
            "1 Rue Prio;75000;Paris;"
            "1 Rue Prio;75000;RNB_PRIO;"
            # BDNB-enriched values (ignored for paired fields)
            "ecole;1980;1000.0;TRUE;"
            "atteint;REF_BDNB;"
            "111111111;222222222;TRUE;BDNB_ID_123;"
            # adresse_principale_id (enriched, resolvable) — must be ignored
            "75056_BDNB_ADR;"
            # User-entered values (must win)
            "1999;500.0;FALSE;"
            "non_atteint;REF_INPUT;"
            "999999999;888888888;"
            "75056_BAN_RESULT\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "999000111")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        b = batiments[0]
        # User-entered values must win for every paired field
        assert b.annee_construction == 1999
        assert b.surface_plancher == 500.0
        assert b.est_chauffe_refroidi is False
        assert b.niveau_hpe == "non_atteint"
        assert b.reference_audit == "REF_INPUT"
        assert b.siren_proprietaire == "999999999"
        assert b.siren_occupant == "888888888"
        # Address: ban_result_id_resolved wins over adresse_principale_id, even
        # though the enriched key 75056_BDNB_ADR is itself resolvable
        assert b.adresse_principale_id == "75056_BAN_RESULT"
        # BDNB-only fields (no user column) are unchanged
        assert b.usage_principal == "ecole"
        assert b.est_occupation_totale is True
        assert b.id_bdnb == "BDNB_ID_123"

    async def test_import_csv_no_address_when_ban_result_resolved_empty(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: ban_result_id_resolved empty but adresse_principale_id (enriched)
               filled and resolvable
        WHEN: POST /sites/import
        THEN: the batiment has no address — there is no fallback to the enriched
              column; the algo-resolved column is the single source
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP No Addr", id="999000222"
        )
        await AdresseFactory.create(
            session=integration_db_session, cle_interop_ban="75056_ENRICHED"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id;"
            "adresse_principale_id;ban_result_id_resolved\n"
            "Bâtiment NoAddr;999000222;Site NoAddr;SRC_FB;"
            "1 Rue FB;75000;Paris;"
            "1 Rue FB;75000;RNB_FB;"
            "75056_ENRICHED;\n"  # ban_result_id_resolved empty → no address
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "999000222")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].adresse_principale_id is None

    async def test_import_csv_op_not_found_is_skipped(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV referencing an OP that does NOT exist in DB
        WHEN: POST /sites/import
        THEN: OP is skipped, response shows 0 ops treated
        """
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "Bâtiment A;999999999;Test;1 Rue X;75001;SRC_001\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 0
        assert data["sitesCrees"] == 0
        assert data["batimentsCrees"] == 0

    async def test_import_csv_missing_required_columns(
        self,
        admin_authenticated_async_client: AsyncClient,
    ):
        """
        GIVEN: A CSV missing required columns
        WHEN: POST /sites/import
        THEN: Returns 422
        """
        csv_content = "batiment_nom;siren\nBâtiment A;123456789\n"

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "SiteImportValidationError"
        assert "Colonnes obligatoires manquantes" in data["message"]

    async def test_import_csv_empty_file(
        self,
        admin_authenticated_async_client: AsyncClient,
    ):
        """
        GIVEN: An empty CSV (header only)
        WHEN: POST /sites/import
        THEN: Returns 422
        """
        csv_content = "batiment_nom;siren;site_nom;site_adresse;site_code_postal\n"

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 422

    async def test_import_csv_requires_ipper_admin(
        self,
        authenticated_async_client: AsyncClient,
    ):
        """
        GIVEN: A non-admin user
        WHEN: POST /sites/import
        THEN: Returns 403
        """
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal\n"
            "Test;123456789;Test;1 Rue X;75001\n"
        )

        response = await authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 403

    async def test_import_csv_multiple_batiments_same_site(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with multiple batiments for the same site
        WHEN: POST /sites/import
        THEN: One site created with multiple batiments
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Multi", id="111111111"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "Bâtiment A;111111111;Site Multi;1 Rue Principale;69001;SRC_A\n"
            "Bâtiment B;111111111;Site Multi;1 Rue Principale;69001;SRC_B\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 2

    async def test_import_csv_multiple_sites_same_op(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with multiple sites for the same OP
        WHEN: POST /sites/import
        THEN: Multiple sites created with their batiments
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Multi Site", id="222222222"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "Bâtiment A1;222222222;Site A;1 Rue A;75001;SRC_A1\n"
            "Bâtiment A2;222222222;Site A;1 Rue A;75001;SRC_A2\n"
            "Bâtiment B1;222222222;Site B;2 Rue B;75002;SRC_B1\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 2
        assert data["batimentsCrees"] == 3

    async def test_import_csv_replaces_existing_data(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP already has sites and batiments
        WHEN: POST /sites/import
        THEN: Old data is deleted and replaced with CSV data
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Replace", id="333333333"
        )

        existing_site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Old Site",
        )
        await BatimentFactory.create(
            session=integration_db_session,
            site=existing_site,
            nom="Old Batiment",
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "New Batiment;333333333;New Site;3 Rue Nouvelle;33000;SRC_NEW\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1
        assert data["sitesSupprimes"] >= 1
        assert data["batimentsSupprimes"] >= 1

        # Verify old site is gone
        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "333333333")
        )
        sites = site_result.scalars().all()
        assert len(sites) == 1
        assert sites[0].nom == "New Site"

    async def test_import_csv_merge_same_source_id(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with multiple rows sharing the same
               (site_nom, site_adresse, site_code_postal, site_source_id)
        WHEN: POST /sites/import
        THEN: Rows are merged into a single batiment, first non-empty value wins
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Merge", id="444444444"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id;"
            "usage_principal;surface_plancher;Typologie bâtiment;"
            "Surface plancher (m²);annee_construction;Année de construction\n"
            "Bâtiment Merged;444444444;Site Merge;1 Rue Merge;69000;SRC_MERGE;"
            ";;Écoles (maternelle / primaire) 🎒;300;;1995\n"
            "Bâtiment Merged;444444444;Site Merge;1 Rue Merge;69000;SRC_MERGE;"
            "ecole;500.5;;;1980;\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1  # Merged!

    async def test_import_csv_multiple_ops(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with data for multiple OPs
        WHEN: POST /sites/import
        THEN: Each OP is processed independently
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 1", id="555555551"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP 2", id="555555552"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "Bâtiment OP1;555555551;Site OP1;1 Rue OP1;75001;SRC_OP1\n"
            "Bâtiment OP2;555555552;Site OP2;2 Rue OP2;75002;SRC_OP2\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 2
        assert data["sitesCrees"] == 2
        assert data["batimentsCrees"] == 2

        op_ids = {d["opId"] for d in data["details"]}
        assert op_ids == {"555555551", "555555552"}

    async def test_import_csv_with_rnb_and_parcelle_resolved(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with rnb_id_retenu and reference_cadastrale_resolved
        WHEN: POST /sites/import
        THEN: BatimentRNB and SiteParcelle associations are created
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP RNB", id="777777777"
        )
        await integration_db_session.commit()

        # Two batiments, same site, each with resolved RNBs and parcelles
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;"
            "rnb_id;rnb_id_retenu;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment A;777777777;Site RNB Test;SRC_A;"
            "1 Rue A;33000;Bordeaux;"
            "1 Rue A;33000;"
            "RNB_INPUT_A;RNB_RES_A;"
            "CAD_A;CAD_RES_A\n"
            "Bâtiment B;777777777;Site RNB Test;SRC_B;"
            "1 Rue A;33000;Bordeaux;"
            "1 Rue A;33000;"
            "RNB_INPUT_B;RNB_RES_B;"
            "CAD_B;CAD_RES_B\n"
        )

        with _patch_parcelle_referentiel(known_refs={"CAD_RES_A", "CAD_RES_B"}):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 2

        # Verify site parcelles
        from app.models.site import SiteParcelle

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "777777777")
        )
        site = site_result.scalars().first()
        assert site.parcelles_import == "CAD_A\nCAD_B"

        parcelle_result = await integration_db_session.execute(
            select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        )
        parcelles = parcelle_result.scalars().all()
        assert len(parcelles) == 2
        parcelle_refs = {p.reference_cadastrale for p in parcelles}
        assert parcelle_refs == {"CAD_RES_A", "CAD_RES_B"}

        # Verify batiment RNBs
        from app.models.batiment import BatimentRNB

        bat_result = await integration_db_session.execute(
            select(Batiment).where(Batiment.site_id == site.id).order_by(Batiment.nom)
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 2
        assert batiments[0].rnbs_import == "RNB_INPUT_A"
        assert batiments[1].rnbs_import == "RNB_INPUT_B"

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiments[0].id)
        )
        rnbs_a = rnb_result.scalars().all()
        assert len(rnbs_a) == 1
        assert rnbs_a[0].rnb_id == "RNB_RES_A"

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiments[1].id)
        )
        rnbs_b = rnb_result.scalars().all()
        assert len(rnbs_b) == 1
        assert rnbs_b[0].rnb_id == "RNB_RES_B"

    async def test_import_csv_with_legacy_cand_rnb_id_column(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV using the pre-rename `cand_rnb_id` column name
        WHEN: POST /sites/import
        THEN: The legacy column is still read and BatimentRNB associations
              are created from it
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP RNB Legacy", id="777777778"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;"
            "rnb_id;cand_rnb_id;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment Legacy;777777778;Site RNB Legacy;SRC_LEGACY;"
            "2 Rue Legacy;33000;Bordeaux;"
            "2 Rue Legacy;33000;"
            "RNB_INPUT_LEGACY;RNB_RES_LEGACY;"
            "CAD_LEGACY;CAD_RES_LEGACY\n"
        )

        with _patch_parcelle_referentiel(known_refs={"CAD_RES_LEGACY"}):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "777777778")
        )
        site = site_result.scalars().first()

        from app.models.batiment import BatimentRNB

        bat_result = await integration_db_session.execute(
            select(Batiment).where(Batiment.site_id == site.id)
        )
        batiment = bat_result.scalars().first()
        assert batiment.rnbs_import == "RNB_INPUT_LEGACY"

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
        )
        rnbs = rnb_result.scalars().all()
        assert len(rnbs) == 1
        assert rnbs[0].rnb_id == "RNB_RES_LEGACY"

    async def test_import_csv_with_semicolon_separated_rnb_ids(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose `rnb_id_retenu` cell lists several RNB ids
               separated by ';' (2026-09-11 mass-import format)
        WHEN: POST /sites/import
        THEN: One BatimentRNB row per identifier is created

        Regression: the whole cell used to be inserted as a single
        `rnb_id` (38 chars for this value), which overflowed the
        `batiment_rnb.rnb_id` column (String(15)) and made the import of the
        whole OP fail with a StringDataRightTruncation DataError.
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP RNB Multi", id="777777779"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;"
            "rnb_id;rnb_id_retenu\n"
            "PROJET PISCINE ETE OFFARD;777777779;PISCINE OFFARD;SRC_OFFARD;"
            "BOULEVARD DU MARECHAL FOCH;49400;Saumur;"
            "BOULEVARD DU MARECHAL FOCH;49400;"
            'JWXE5RNWS8Y7;"JWXE5RNWS8Y7;FM243SJMF274;GXDMWCWQW9WS"\n'
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsEnErreur"] == []
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        from app.models.batiment import BatimentRNB

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "777777779")
        )
        batiment = bat_result.scalars().one()

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
        )
        rnb_ids = {rnb.rnb_id for rnb in rnb_result.scalars().all()}
        assert rnb_ids == {"JWXE5RNWS8Y7", "FM243SJMF274", "GXDMWCWQW9WS"}

        rnb_warnings = [
            w for w in data["details"][0]["avertissements"] if w["champ"] == "rnb_id"
        ]
        assert rnb_warnings == []

    async def test_import_csv_rnb_id_too_long_is_skipped_with_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose `rnb_id_retenu` cell holds an identifier longer than
               the `batiment_rnb.rnb_id` column, next to a valid one
        WHEN: POST /sites/import
        THEN: The valid identifier is stored, the over-long one is dropped with
              a visible warning, and the rest of the OP import succeeds
              (instead of failing the whole OP on a DB DataError)
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP RNB Long", id="777777780"
        )
        await integration_db_session.commit()

        too_long = "A" * 16  # one char more than the batiment_rnb.rnb_id column
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "bat_adresse;bat_code_postal;rnb_id_retenu\n"
            "Bâtiment Long;777777780;Site Long;SRC_LONG;"
            "1 Rue Long;49400;Saumur;"
            '1 Rue Long;49400;"JWXE5RNWS8Y7;AAAAAAAAAAAAAAAA"\n'
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsEnErreur"] == []
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        from app.models.batiment import BatimentRNB

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "777777780")
        )
        batiment = bat_result.scalars().one()

        rnb_result = await integration_db_session.execute(
            select(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
        )
        rnb_ids = {rnb.rnb_id for rnb in rnb_result.scalars().all()}
        assert rnb_ids == {"JWXE5RNWS8Y7"}

        rnb_warnings = [
            w for w in data["details"][0]["avertissements"] if w["champ"] == "rnb_id"
        ]
        assert len(rnb_warnings) == 1
        assert too_long in rnb_warnings[0]["message"]
        assert "RNB" in rnb_warnings[0]["message"]
        assert rnb_warnings[0]["batimentNom"] == "Bâtiment Long"

    async def test_import_csv_non_siren_value_reported_as_invalid_siren(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose siren column holds an owner name ("Etat") instead of
               a SIREN — a value that can never match an OP
        WHEN: POST /sites/import
        THEN: No OP is processed and the global warning says the SIREN is
              invalid (not the misleading "OP introuvable en base")
        """
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "TRIBUNES;Etat;HIPPODROME DE VERRIE;1 les landes de Rou;49400;SRC_ETAT\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 0
        assert data["sitesCrees"] == 0
        assert data["batimentsCrees"] == 0

        assert len(data["avertissements"]) == 1
        warning = data["avertissements"][0]
        assert warning["opId"] == "Etat"
        assert "SIREN invalide" in warning["message"]
        assert "Etat" in warning["message"]

    async def test_import_csv_op_not_found_is_reported_as_missing_op(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose siren is a well-formed but unknown SIREN
        WHEN: POST /sites/import
        THEN: The global warning still reports a missing OP in base
        """
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;site_source_id\n"
            "Bâtiment Inconnu;999999998;Site Inconnu;1 Rue X;75001;SRC_UNKNOWN\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 0
        assert len(data["avertissements"]) == 1
        assert "introuvable en base" in data["avertissements"][0]["message"]

    async def test_import_csv_with_semicolon_separated_parcelles(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose raw and resolved parcelle cells each hold several
               references separated by ';'
        WHEN: POST /sites/import
        THEN: Each reference is handled individually: raw references are
              buffered one per line and every known resolved reference gets
              its own SiteParcelle row
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Parcelles Multi",
            id="888555666",
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment Multi;888555666;Site Parcelles Multi;SRC_MULTI;"
            "3 Rue du Port;44470;Carquefou;"
            '"CAD_A;CAD_B";"CAD_RES_A;CAD_RES_B"\n'
        )

        with _patch_parcelle_referentiel(known_refs={"CAD_RES_A", "CAD_RES_B"}):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        from app.models.site import SiteParcelle

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "888555666")
        )
        site = site_result.scalars().first()
        assert site is not None
        assert site.parcelles_import == "CAD_A\nCAD_B"

        parcelle_result = await integration_db_session.execute(
            select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        )
        parcelle_refs = {
            p.reference_cadastrale for p in parcelle_result.scalars().all()
        }
        assert parcelle_refs == {"CAD_RES_A", "CAD_RES_B"}

    async def test_import_csv_unrecognized_address_with_valid_parcelle_is_localized(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose address has no BAN key but whose parcelle is known
               to the referentiel
        WHEN: POST /sites/import
        THEN: The site is localized, has no BAN address and keeps its import
              address
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Adresse Non Reconnue",
            id="888111333",
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "ban_result_id_resolved;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment Port;888111333;Site Adresse Non Reconnue;SRC_ADR_1;"
            "1 Rue du Port;44470;Carquefou;"
            ";"
            "CAD_ADR;CAD_ADR_RES\n"
        )

        with _patch_parcelle_referentiel(known_refs={"CAD_ADR_RES"}):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        assert response.json()["sitesCrees"] == 1

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "888111333")
        )
        site = site_result.scalars().first()
        assert site is not None
        assert site.est_non_localise is False
        assert site.adresse_principale_id is None
        assert site.adresse_label_import == "1 Rue du Port"
        assert site.code_postal_import == "44470"
        assert site.nom_commune_import == "Carquefou"

    async def test_import_csv_unknown_parcelle_buffered_with_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose resolved parcelle is unknown to the referentiel
        WHEN: POST /sites/import
        THEN: The site is created without SiteParcelle, the value stays in
              parcelles_import only and a champ="parcelles" warning is emitted
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Parcelle Inconnue",
            id="888111222",
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment Parcelle;888111222;Site Parcelle Inconnue;SRC_PARC_1;"
            "1 Rue du Port;44470;Carquefou;"
            "en cours de numerotation;en cours de numerotation\n"
        )

        with _patch_parcelle_referentiel():
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1

        from app.models.site import SiteParcelle

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "888111222")
        )
        site = site_result.scalars().first()
        assert site is not None
        assert site.parcelles_import == "en cours de numerotation"
        assert site.est_non_localise is True

        parcelle_result = await integration_db_session.execute(
            select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        )
        assert parcelle_result.scalars().all() == []

        parcelle_warnings = [
            w for w in data["details"][0]["avertissements"] if w["champ"] == "parcelles"
        ]
        assert len(parcelle_warnings) == 1
        assert "en cours de numerotation" in parcelle_warnings[0]["message"]
        assert "inconnue du référentiel" in parcelle_warnings[0]["message"]
        assert parcelle_warnings[0]["siteNom"] == "Site Parcelle Inconnue"

    async def test_import_csv_parcelle_referentiel_failure_buffered_with_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with a resolved parcelle and an unreadable referentiel
        WHEN: POST /sites/import
        THEN: No SiteParcelle is created, the value is added to
              parcelles_import and a "non vérifiée" warning is emitted
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Parcelle Echec", id="888333444"
        )
        await integration_db_session.commit()

        # Raw column intentionally empty: the buffered value must come from
        # the rejected resolved reference.
        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;"
            "site_adresse;site_code_postal;commune;"
            "reference_cadastrale;reference_cadastrale_resolved\n"
            "Bâtiment Echec;888333444;Site Parcelle Echec;SRC_PARC_2;"
            "2 Rue du Port;44470;Carquefou;"
            ";44026000AB0807\n"
        )

        with _patch_parcelle_referentiel(failed_refs={"44026000AB0807"}):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1

        from app.models.site import SiteParcelle

        site_result = await integration_db_session.execute(
            select(Site).where(Site.op_id == "888333444")
        )
        site = site_result.scalars().first()
        assert site is not None
        assert site.parcelles_import == "44026000AB0807"

        parcelle_result = await integration_db_session.execute(
            select(SiteParcelle).where(SiteParcelle.site_id == site.id)
        )
        assert parcelle_result.scalars().all() == []

        parcelle_warnings = [
            w for w in data["details"][0]["avertissements"] if w["champ"] == "parcelles"
        ]
        assert len(parcelle_warnings) == 1
        assert "44026000AB0807" in parcelle_warnings[0]["message"]
        assert "non vérifiée" in parcelle_warnings[0]["message"]

    async def test_import_csv_creates_pdls(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with PDL columns (electricite, gaz, RCU, etc.)
        WHEN: POST /sites/import
        THEN: PDLs are created and linked to batiments via DistributionPDL
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP PDL", id="888888888"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.;Compteur comm. (elec);"
            "N° compteur gaz;Compteur comm. (gaz);"
            "N° Réseau de chaleur urbain;"
            "N°  Bois (plaquettes, bûches)\n"
            "Bâtiment PDL;888888888;Site PDL;1 Rue PDL;75001;SRC_PDL;"
            "PRM123456789;TRUE;"
            "PCE987654321;FALSE;"
            "RCU111;"
            "BOIS222\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1
        assert data["pdlsCrees"] == 4
        assert data["pdlsSupprimes"] == 0
        assert data["details"][0]["pdlsCrees"] == 4

        # Verify PDLs in DB
        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import (
            PDL,
            PDLRCURFU,
            DistributionPDL,
            PDLElectricite,
            PDLGazNaturel,
            PDLOffNetwork,
        )

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(
                selectin_polymorphic(
                    PDL, [PDLElectricite, PDLGazNaturel, PDLRCURFU, PDLOffNetwork]
                )
            )
            .where(PDL.op_id == "888888888")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 4

        # Verify each PDL type
        pdl_types = {p.type_energie for p in pdls}
        assert "electricite" in pdl_types
        assert "gaz_naturel" in pdl_types
        assert "rcu" in pdl_types
        assert "bois_buches" in pdl_types

        # Verify DistributionPDL links
        for pdl in pdls:
            dist_result = await integration_db_session.execute(
                select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
            )
            dists = dist_result.scalars().all()
            assert len(dists) == 1
            assert dists[0].percentage == 100.0
            assert dists[0].batiment_id is not None

        # Verify est_communicant flags
        elec_pdl = next(p for p in pdls if p.type_energie == "electricite")
        assert elec_pdl.est_communicant is True

        gaz_pdl = next(p for p in pdls if p.type_energie == "gaz_naturel")
        assert gaz_pdl.est_communicant is False

    async def test_import_csv_defers_enedis_verification_for_prm_pdls(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with a 14-digit PRM electricity PDL, a non-PRM electricity
               PDL and a gas PDL
        WHEN: POST /sites/import
        THEN: Only the PRM electricity PDL is queued for the Enedis
              verification that computes ``distributeur``/``est_communicant``
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP PDL Verif", id="888888891"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.;Compteur comm. (elec);"
            "N° compteur gaz\n"
            "Bâtiment Verif;888888891;Site Verif;1 Rue PDL;75001;SRC_VERIF;"
            '"50002407698710;PRM123456789";TRUE;'
            "PCE987654321\n"
        )

        with patch(
            "app.services.site_import.defer_pdl_verification",
            AsyncMock(return_value=True),
        ) as defer_mock:
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200, response.text
        assert response.json()["pdlsCrees"] == 3

        prm_pdl_id = await integration_db_session.scalar(
            select(PDLElectricite.id).where(
                PDLElectricite.pdl_identifier == "50002407698710"
            )
        )
        assert prm_pdl_id is not None
        defer_mock.assert_awaited_once_with(
            prm_pdl_id, "888888891", schedule_in_seconds=0
        )

    async def test_import_csv_with_semicolon_separated_pdls(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose 'N° compteur élec.' cell holds several PDL
               identifiers separated by ';'
        WHEN: POST /sites/import
        THEN: One PDL per identifier is created, each linked to the batiment
              via DistributionPDL, and the est_communicant flag applies to all of
              them
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP PDL Multi", id="888888889"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.;Compteur comm. (elec);"
            "N° compteur gaz\n"
            "Bâtiment PDL Multi;888888889;Site PDL Multi;1 Rue PDL;75001;SRC_PDL_M;"
            '"50002407698710;50002407698711";TRUE;'
            "PCE987654321\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["batimentsCrees"] == 1
        assert data["pdlsCrees"] == 3
        assert data["details"][0]["pdlsCrees"] == 3

        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import (
            PDL,
            DistributionPDL,
            PDLElectricite,
            PDLGazNaturel,
        )

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(selectin_polymorphic(PDL, [PDLElectricite, PDLGazNaturel]))
            .where(PDL.op_id == "888888889")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 3

        elec_pdls = [p for p in pdls if p.type_energie == "electricite"]
        assert {p.pdl_identifier for p in elec_pdls} == {
            "50002407698710",
            "50002407698711",
        }
        assert all(p.est_communicant is True for p in elec_pdls)

        gaz_pdls = [p for p in pdls if p.type_energie == "gaz_naturel"]
        assert len(gaz_pdls) == 1
        assert gaz_pdls[0].pdl_identifier == "PCE987654321"

        # Every PDL is linked to the batiment
        for pdl in pdls:
            dist_result = await integration_db_session.execute(
                select(DistributionPDL).where(DistributionPDL.pdl_id == pdl.id)
            )
            dists = dist_result.scalars().all()
            assert len(dists) == 1
            assert dists[0].percentage == 100.0

    async def test_import_csv_with_semicolon_pdls_partial_invalid(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A 'N° compteur élec.' cell mixing a valid identifier and an
               invalid one (scientific notation)
        WHEN: POST /sites/import
        THEN: The valid identifier still yields a PDL and a warning is
              reported for the rejected one only
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP PDL Mixed", id="888888890"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.\n"
            "Bâtiment PDL Mixed;888888890;Site PDL Mixed;1 Rue PDL;75001;SRC_PDL_X;"
            '"50002407698710;2,3103E+13"\n'
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["batimentsCrees"] == 1
        assert data["pdlsCrees"] == 1
        assert len(data["details"][0]["avertissements"]) == 1
        warning = data["details"][0]["avertissements"][0]
        assert warning["champ"] == "pdl_identifier"
        assert "2,3103E+13" in warning["message"]

        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import PDL, PDLElectricite

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(selectin_polymorphic(PDL, [PDLElectricite]))
            .where(PDL.op_id == "888888890")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 1
        assert pdls[0].pdl_identifier == "50002407698710"

    async def test_import_csv_parses_french_bool_values(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV using French spreadsheet boolean spellings such as
               "✅ Oui" / "❌ Non" for est_chauffe_refroidi and est_communicant
        WHEN: POST /sites/import
        THEN: The boolean values are stored correctly
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Bool", id="999111222"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "Chauffé / refroidi;"
            "N° compteur élec.;Compteur comm. (elec);"
            "N° compteur gaz;Compteur comm. (gaz)\n"
            "Bâtiment Bool;999111222;Site Bool;1 Rue Bool;75001;SRC_BOOL;"
            "✅ Oui;"
            "PRM123456789;✅ Oui;"
            "PCE987654321;❌ Non\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1
        assert data["pdlsCrees"] == 2

        bat_result = await integration_db_session.execute(
            select(Batiment).join(Site).where(Site.op_id == "999111222")
        )
        batiments = bat_result.scalars().all()
        assert len(batiments) == 1
        assert batiments[0].est_chauffe_refroidi is True

        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import PDL, PDLElectricite, PDLGazNaturel

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(selectin_polymorphic(PDL, [PDLElectricite, PDLGazNaturel]))
            .where(PDL.op_id == "999111222")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 2

        elec_pdl = next(p for p in pdls if p.type_energie == "electricite")
        assert elec_pdl.est_communicant is True

        gaz_pdl = next(p for p in pdls if p.type_energie == "gaz_naturel")
        assert gaz_pdl.est_communicant is False

    async def test_import_csv_scientific_notation_pdl_rejected_with_warning(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose gaz PDL column holds the Excel artifact '2,3103E+13'
        WHEN: POST /sites/import
        THEN: The PDL is not created and a visible warning reports the raw value
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Sci", id="777111222"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur gaz;Compteur comm. (gaz)\n"
            "Bâtiment Sci;777111222;Site Sci;1 Rue Sci;75001;SRC_SCI;"
            "2,3103E+13;FALSE\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 1
        assert data["pdlsCrees"] == 0

        from app.models.pdl import PDL

        pdl_result = await integration_db_session.execute(
            select(PDL).where(PDL.op_id == "777111222")
        )
        assert pdl_result.scalars().all() == []

        pdl_warnings = [
            w
            for w in data["details"][0]["avertissements"]
            if w["champ"] == "pdl_identifier"
        ]
        assert len(pdl_warnings) == 1
        assert "2,3103E+13" in pdl_warnings[0]["message"]
        assert "notation scientifique" in pdl_warnings[0]["message"]
        assert pdl_warnings[0]["batimentNom"] == "Bâtiment Sci"

    async def test_import_csv_spaced_pdl_identifier_normalized(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV whose gaz PDL column holds '231 421 128 402 44'
               (Excel thousand-separator spaces)
        WHEN: POST /sites/import
        THEN: The PDL is created with the normalized identifier and no warning
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Spaced", id="777333444"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur gaz;Compteur comm. (gaz)\n"
            "Bâtiment Spaced;777333444;Site Spaced;2 Rue Spaced;75002;SRC_SPC;"
            "231 421 128 402 44;FALSE\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["pdlsCrees"] == 1

        from app.models.pdl import PDL

        pdl_result = await integration_db_session.execute(
            select(PDL).where(PDL.op_id == "777333444")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 1
        assert pdls[0].pdl_identifier == "23142112840244"

        pdl_warnings = [
            w
            for w in data["details"][0]["avertissements"]
            if w["champ"] == "pdl_identifier"
        ]
        assert pdl_warnings == []

    async def test_import_csv_replaces_pdls(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP already has PDLs
        WHEN: POST /sites/import with new CSV data
        THEN: Old PDLs are deleted and replaced with new ones
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Replace PDL",
            id="999999998",
        )
        existing_site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Old Site"
        )
        existing_bat = await BatimentFactory.create(
            session=integration_db_session, site=existing_site, nom="Old Bat"
        )
        await integration_db_session.commit()

        # Manually create an old PDL
        from app.models.pdl import DistributionPDL, PDLElectricite

        old_pdl = PDLElectricite(
            op_id="999999998",
            type_energie="electricite",
            pdl_identifier="OLD_PRM",
            unit="kwh",
            mandat_status="not_applicable",
            est_communicant=False,
        )
        integration_db_session.add(old_pdl)
        await integration_db_session.flush()
        integration_db_session.add(
            DistributionPDL(
                pdl_id=old_pdl.id,
                site_id=existing_site.id,
                batiment_id=existing_bat.id,
                percentage=100.0,
            )
        )
        await integration_db_session.commit()

        # Now import new CSV with a different PDL
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.\n"
            "New Bat;999999998;New Site;2 Rue New;75002;SRC_NEW;"
            "NEW-PRM-123\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["pdlsCrees"] == 1
        assert data["pdlsSupprimes"] == 1

        # Verify old PDL is gone
        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import (
            PDL,
            PDLRCURFU,
            PDLElectricite,
            PDLGazNaturel,
            PDLOffNetwork,
        )

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(
                selectin_polymorphic(
                    PDL, [PDLElectricite, PDLGazNaturel, PDLRCURFU, PDLOffNetwork]
                )
            )
            .where(PDL.op_id == "999999998")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 1
        assert pdls[0].pdl_identifier == "NEW-PRM-123"

    async def test_import_csv_keeps_the_water_meters_of_the_op(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP with a water meter holding a yearly volume and an energy
               PDL, both attached to a site
        WHEN: POST /sites/import with a CSV that describes none of them
        THEN: The energy PDL is replaced, the water meter and its volume survive
              detached from the new sites, and the report says so
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Eau Import",
            id="999999997",
        )
        existing_site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Old Site"
        )
        eau = await PDLEauFactory.create(
            session=integration_db_session, op=op, pdl_identifier="CPT-EAU-0001"
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=eau, site=existing_site
        )
        volume = await ConsommationEauFactory.create(
            session=integration_db_session, pdl=eau, annee=2024, volume=980.0
        )
        energie = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="OLD-PRM-123"
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=energie, site=existing_site
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id\n"
            "New Bat;999999997;New Site;2 Rue New;75002;SRC_NEW\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["pdlsSupprimes"] == 1
        assert any(
            "compteur(s) d'eau conservé(s) mais détaché(s)" in warning["message"]
            for warning in data["details"][0]["avertissements"]
        )

        kept = (
            await integration_db_session.execute(
                select(PDLEau).where(PDLEau.id == eau.id)
            )
        ).scalar_one()
        assert kept.pdl_identifier == "CPT-EAU-0001"
        assert (
            await integration_db_session.execute(
                select(ConsommationEau).where(ConsommationEau.id == volume.id)
            )
        ).scalar_one()
        assert (
            await integration_db_session.execute(
                select(DistributionPDL).where(DistributionPDL.pdl_id == eau.id)
            )
        ).first() is None

    async def test_import_csv_ignores_a_number_held_by_a_kept_water_meter(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP whose water meter holds a number
        WHEN: POST /sites/import with a CSV giving that number to an energy PDL
        THEN: The row is ignored with a warning, and the organism keeps a single
              PDL on that number
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Eau Conflit",
            id="999999996",
        )
        _ = await PDLEauFactory.create(
            session=integration_db_session, op=op, pdl_identifier="CPT-EAU-0002"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;N° compteur élec.\n"
            "New Bat;999999996;New Site;2 Rue New;75002;SRC_NEW;CPT-EAU-0002\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["pdlsCrees"] == 0
        assert any(
            "il est porté par un compteur d'eau conservé" in warning["message"]
            for warning in data["details"][0]["avertissements"]
        )
        pdls = (
            (
                await integration_db_session.execute(
                    select(PDL).where(
                        PDL.op_id == "999999996", PDL.pdl_identifier == "CPT-EAU-0002"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [pdl.energy_class for pdl in pdls] == ["eau"]

    async def test_import_csv_shared_pdl_across_batiments(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: A CSV with the same PDL identifier appearing in multiple batiments
               (shared PDL between batiments)
        WHEN: POST /sites/import
        THEN: A single PDL is created with multiple DistributionPDL rows,
              one per batiment sharing the PDL
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test OP Shared PDL",
            id="777777778",
        )
        await integration_db_session.commit()

        # Two batiments in the same site, sharing the same electricite PDL
        csv_content = (
            "batiment_nom;siren;site_nom;site_adresse;site_code_postal;"
            "site_source_id;"
            "N° compteur élec.;Compteur comm. (elec)\n"
            "Bâtiment A;777777778;Site Shared;1 Rue Shared;75001;SRC_A;"
            "PRM-SHARED-001;TRUE\n"
            "Bâtiment B;777777778;Site Shared;1 Rue Shared;75001;SRC_B;"
            "PRM-SHARED-001;TRUE\n"
        )

        response = await admin_authenticated_async_client.post(
            build_api_url("sites/import"),
            files={
                "file": (
                    "test.csv",
                    io.BytesIO(csv_content.encode("utf-8")),
                    "text/csv",
                )
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 2
        # Only 1 PDL created (shared), not 2
        assert data["pdlsCrees"] == 1
        assert data["pdlsSupprimes"] == 0
        assert data["details"][0]["pdlsCrees"] == 1

        # Verify in DB: only one PDL
        from sqlalchemy.orm import selectin_polymorphic

        from app.models.pdl import (
            PDL,
            PDLRCURFU,
            DistributionPDL,
            PDLElectricite,
            PDLGazNaturel,
            PDLOffNetwork,
        )

        pdl_result = await integration_db_session.execute(
            select(PDL)
            .options(
                selectin_polymorphic(
                    PDL, [PDLElectricite, PDLGazNaturel, PDLRCURFU, PDLOffNetwork]
                )
            )
            .where(PDL.op_id == "777777778")
        )
        pdls = pdl_result.scalars().all()
        assert len(pdls) == 1
        assert pdls[0].pdl_identifier == "PRM-SHARED-001"
        assert pdls[0].type_energie == "electricite"
        assert pdls[0].est_communicant is True

        # Verify two DistributionPDL rows (one per batiment)
        dist_result = await integration_db_session.execute(
            select(DistributionPDL).where(DistributionPDL.pdl_id == pdls[0].id)
        )
        dists = dist_result.scalars().all()
        assert len(dists) == 2
        # Each distribution should point to a different batiment
        bat_ids = {d.batiment_id for d in dists}
        assert len(bat_ids) == 2
        for d in dists:
            assert d.percentage == 50.0  # Equal split: 100% / 2
            assert d.site_id is not None
            assert d.batiment_id is not None


class TestSiteImportReferentielFailure:
    """A broken referentiel read must not abort the import transaction."""

    async def test_a_failed_address_read_does_not_poison_the_import(
        self,
        admin_authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """GIVEN the referentiel read fails on the request's own session (a
        timeout behind a lock, a missing grant), leaving the transaction in
        ``InFailedSqlTransaction``
        WHEN POST /sites/import resolves its addresses from the referentiel
        THEN the failure is recorded as a non-fatal warning and the import
        carries on: the OP's previous sites are still replaced and the new ones
        created.
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Test OP Referentiel KO", id="555444333"
        )
        # A site of a previous import, which this one must replace.
        await SiteFactory.create(
            session=integration_db_session, op_id="555444333", nom="Ancien site"
        )
        await integration_db_session.commit()

        csv_content = (
            "batiment_nom;siren;site_nom;site_source_id;ban_result_id_resolved;"
            "site_adresse;site_code_postal;commune\n"
            "Bâtiment Import;555444333;Site Réimporté;SRC_KO;75056_BAN_99999;"
            "9 Rue du Référentiel;44470;Carquefou\n"
        )

        # The address is unknown locally: the import asks the referentiel for
        # it, on the request's session, and the query blows up.
        broken_fetch = text(
            "SELECT 1/0 WHERE CAST(:cle_interop_bans AS text[]) IS NOT NULL"
        )
        with patch.object(referentiel_repository, "FETCH_ADRESSE", broken_fetch):
            response = await admin_authenticated_async_client.post(
                build_api_url("sites/import"),
                files={
                    "file": (
                        "test.csv",
                        io.BytesIO(csv_content.encode("utf-8")),
                        "text/csv",
                    )
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sitesCrees"] == 1

        messages = [w["message"] for w in data["details"][0]["avertissements"]]
        assert any("Échec de la résolution des adresses" in m for m in messages)

        sites = (
            (
                await integration_db_session.execute(
                    select(Site).where(Site.op_id == "555444333")
                )
            )
            .scalars()
            .all()
        )
        assert [site.nom for site in sites] == ["Site Réimporté"]
