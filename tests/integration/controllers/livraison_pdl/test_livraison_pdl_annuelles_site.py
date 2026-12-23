"""Integration tests for GET /sites/{site_id}/livraisons-pdl/annuelles."""

from datetime import date
from uuid import uuid4

from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES
from app.enums.energy_type import EnergyTypeEnum

from tests.factory.batiment import BatimentFactory
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.integration.controllers.livraison_pdl.conftest import grant_editor_role
from tests.utils import build_api_url


def _url(site_id) -> str:
    return build_api_url(f"sites/{site_id}/livraisons-pdl/annuelles")


def _pdl_url() -> str:
    return build_api_url("livraisons-pdl/annuelles")


async def _add_livraisons(session, pdl, jours: dict[date, float]):
    for jour, quantite in jours.items():
        await LivraisonFactory.create(
            session=session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=jour,
            quantite_livree=quantite,
            unit="litre",
        )


_CLIMAT_KEYS = ("quantiteAjustee", "quantiteKwhAjustee", "ajustement")


def _brut(agregation: dict) -> dict:
    """Annual aggregation without the climatic adjustment keys, which have their own tests."""
    return {k: v for k, v in agregation.items() if k not in _CLIMAT_KEYS}


def _by_year(item: dict) -> dict[int, dict]:
    return {a["annee"]: a for a in item["agregations"]}


class TestListLivraisonsPDLAnnuellesBySite:
    """Tests for GET /sites/{site_id}/livraisons-pdl/annuelles."""

    async def test_list_annuelles_sites_mode_prorates_by_rate(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A 70/30 PDL yields 70 % of its yearly total on site A, 30 % on B."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site_a = livraison_site_hierarchy["site"]
        site_b = await SiteFactory.create(
            session=integration_db_session, op_id=livraison_site_hierarchy["op"].id
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=70
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_b, percentage=30
        )
        await _add_livraisons(
            integration_db_session,
            pdl,
            {date(2024, 1, 15): 1000.0, date(2024, 7, 2): 234.56},
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site_a.id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        item = data["items"][0]
        assert item["pdlId"] == str(pdl.id)
        assert item["pdlIdentifier"] == pdl.pdl_identifier
        assert item["typeEnergie"] == "fioul_domestique"
        assert item["unit"] == "litre"
        assert item["tauxAffectation"] == 70.0
        assert _brut(_by_year(item)[2024]) == {
            "annee": 2024,
            "quantite": 864.19,
            "quantiteKwh": 8615.99,
            "statut": "renseignee",
            "nombreLivraisons": 2,
        }

        response = await authenticated_async_client.get(_url(site_b.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 30.0
        assert _by_year(item)[2024]["quantite"] == 370.37

    async def test_list_annuelles_batiments_mode_sums_building_rates(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """In batiments mode the site rate is the sum of its buildings' rates."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        bat_a = await BatimentFactory.create(session=integration_db_session, site=site)
        bat_b = await BatimentFactory.create(session=integration_db_session, site=site)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_a, percentage=40
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_b, percentage=20
        )
        await _add_livraisons(integration_db_session, pdl, {date(2024, 1, 15): 1234.56})
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 60.0
        assert _by_year(item)[2024]["quantite"] == 740.74

    async def test_list_annuelles_year_window_matches_pdl_view(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """At 100 % the site view equals GET /livraisons-pdl/annuelles."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await _add_livraisons(
            integration_db_session,
            pdl,
            {date(2024, 1, 15): 100.0, date(2024, 9, 3): 200.5},
        )
        await integration_db_session.commit()

        site_response = await authenticated_async_client.get(_url(site.id))
        pdl_response = await authenticated_async_client.get(
            _pdl_url(), params={"pdlId": str(pdl.id)}
        )

        assert site_response.status_code == 200
        assert pdl_response.status_code == 200
        agregations = site_response.json()["items"][0]["agregations"]
        pdl_items = pdl_response.json()["items"]
        # The adjusted share is a PDL-view signal, null in the site view: this
        # site has no station, so its PDL is not adjusted and lists it alone.
        # Everything else is identical.
        for item in pdl_items:
            assert item["ajustement"].pop("partAjustee") == 0.0
            [seul] = item["ajustement"].pop("sitesNonAjustes")
            assert (seul["taux"], seul["motifAbsence"]) == (1.0, "site_sans_station")
        for item in agregations:
            assert item["ajustement"].pop("partAjustee") is None
            assert item["ajustement"].pop("sitesNonAjustes") is None
        assert agregations == pdl_items
        assert [a["annee"] for a in agregations] == list(
            range(ANNEE_DEBUT_AGREGATIONS_ANNUELLES, date.today().year + 1)
        )

    async def test_list_annuelles_rate_zero_keeps_real_statuses_and_counts(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Statuses and counts describe the PDL; only quantities are prorated."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=0
        )
        await _add_livraisons(
            integration_db_session,
            pdl,
            {date(2024, 1, 15): 100.0, date(2024, 9, 3): 200.0},
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 0.0
        assert _brut(_by_year(item)[2024]) == {
            "annee": 2024,
            "quantite": 0.0,
            "quantiteKwh": 0.0,
            "statut": "renseignee",
            "nombreLivraisons": 2,
        }
        assert _by_year(item)[2023]["statut"] == "aucune_livraison"

    async def test_list_annuelles_pdl_without_deliveries_exposes_whole_window(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An attached PDL without any delivery still exposes every year."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        agregations = data["items"][0]["agregations"]
        assert [a["annee"] for a in agregations] == list(
            range(ANNEE_DEBUT_AGREGATIONS_ANNUELLES, date.today().year + 1)
        )
        assert {a["quantite"] for a in agregations} == {0.0}
        assert {a["nombreLivraisons"] for a in agregations} == {0}
        assert agregations[0]["statut"] == "aucune_livraison"
        assert agregations[-1]["statut"] == "annee_en_cours"

    async def test_list_annuelles_pdl_on_other_site_not_returned(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL attached only to another site of the OP is not listed."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        op = livraison_site_hierarchy["op"]
        pdl = livraison_site_hierarchy["pdl"]
        site_a = livraison_site_hierarchy["site"]
        site_b = await SiteFactory.create(session=integration_db_session, op_id=op.id)
        other_pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=op,
            type_energie=EnergyTypeEnum.propane.value,
            unit="kg",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=100
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=other_pdl, site=site_b, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site_a.id))

        assert response.status_code == 200
        assert [item["pdlId"] for item in response.json()["items"]] == [str(pdl.id)]

    async def test_list_annuelles_excludes_network_pdl(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A network PDL attached to the site is excluded (consumptions only)."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        op = livraison_site_hierarchy["op"]
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        elec = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=elec, site=site, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert [item["pdlId"] for item in response.json()["items"]] == [str(pdl.id)]

    async def test_list_annuelles_site_without_distribution_returns_empty(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A site with no attached off-network PDL returns an empty list."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        site = livraison_site_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_list_annuelles_orders_pdls_by_type_then_identifier(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """PDLs are sorted by energy type (enum order) then identifier."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        op = livraison_site_hierarchy["op"]
        fioul = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        bois = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=op,
            type_energie=EnergyTypeEnum.bois_buches.value,
            unit="stere",
        )
        for pdl in (fioul, bois):
            await DistributionPDLSitesFactory.create(
                session=integration_db_session, pdl=pdl, site=site, percentage=100
            )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert [item["typeEnergie"] for item in response.json()["items"]] == [
            "bois_buches",
            "fioul_domestique",
        ]

    async def test_list_annuelles_access_denied_returns_404(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
    ):
        """Without a role on the OP the site is hidden (404, not 403)."""
        site = livraison_site_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 404

    async def test_list_annuelles_unknown_site_returns_404(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An unknown site id is a 404."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )

        response = await authenticated_async_client.get(_url(uuid4()))

        assert response.status_code == 404


class TestQuantiteKwhAnnuelles:
    """quantiteKwh of the annual deliveries: each row on its own unit."""

    async def test_pdl_with_deliveries_in_two_units_sums_converted_rows(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN a wood-chips PDL attached at 100 % with 2 000 kg (× 2,7) and 3 000 kWh (× 1) in 2025
        WHEN the annual site view is listed
        THEN quantite stays the raw sum (5 000) and quantiteKwh is 8 400,
             on the site view and on the PDL view alike
        """
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        op = livraison_site_hierarchy["op"]
        site = livraison_site_hierarchy["site"]
        pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=op,
            type_energie=EnergyTypeEnum.plaquettes_forestieres.value,
            unit="kg",
            custom_identifier="PDL_BOIS_001",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=date(2025, 3, 3),
            quantite_livree=2000.0,
            unit="kg",
        )
        await LivraisonFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=date(2025, 3, 20),
            quantite_livree=3000.0,
            unit="kwh",
        )
        await integration_db_session.commit()

        site_view = await authenticated_async_client.get(_url(site.id))
        pdl_view = await authenticated_async_client.get(
            _pdl_url(), params={"pdlId": str(pdl.id)}
        )

        assert site_view.status_code == 200, site_view.content
        (item,) = [i for i in site_view.json()["items"] if i["pdlId"] == str(pdl.id)]
        year = _by_year(item)[2025]
        assert year["quantite"] == 5000.0
        assert year["quantiteKwh"] == 8400.0

        assert pdl_view.status_code == 200, pdl_view.content
        pdl_year = {a["annee"]: a for a in pdl_view.json()["items"]}[2025]
        assert pdl_year["quantiteKwh"] == 8400.0
