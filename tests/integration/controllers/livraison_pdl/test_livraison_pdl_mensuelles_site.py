"""Integration tests for GET /sites/{site_id}/livraisons-pdl/mensuelles."""

from datetime import date
from uuid import uuid4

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


def _brut(livraisons: list[dict]) -> list[dict]:
    """Monthly lines without the climatic adjustment keys, which have their own tests."""
    return [{k: v for k, v in m.items() if k not in _CLIMAT_KEYS} for m in livraisons]


_CLIMAT_KEYS = ("quantiteAjustee", "quantiteKwhAjustee", "ajustement")


def _url(site_id) -> str:
    return build_api_url(f"sites/{site_id}/livraisons-pdl/mensuelles")


async def _add_livraison(session, pdl, jour: date, quantite: float, cout=None):
    return await LivraisonFactory.create(
        session=session,
        pdl=pdl,
        pdl_id=pdl.id,
        date_livraison=jour,
        quantite_livree=quantite,
        unit="litre",
        cout=cout,
    )


class TestListLivraisonsPDLMensuellesBySite:
    """Tests for GET /sites/{site_id}/livraisons-pdl/mensuelles."""

    async def test_list_mensuelles_sites_mode_sums_month_then_prorates(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Two deliveries of a month are summed, then 70 % goes to site A, 30 % to B."""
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
        await _add_livraison(
            integration_db_session, pdl, date(2025, 1, 5), 1000.0, cout=600.0
        )
        await _add_livraison(
            integration_db_session, pdl, date(2025, 1, 25), 234.56, cout=400.0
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
        assert _brut(item["livraisons"]) == [
            {
                "annee": 2025,
                "mois": 1,
                "quantite": 864.19,
                "quantiteKwh": 8615.99,
                "cout": 700.0,
                "nombreLivraisons": 2,
            }
        ]

        response = await authenticated_async_client.get(_url(site_b.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 30.0
        assert item["livraisons"][0]["quantite"] == 370.37
        assert item["livraisons"][0]["cout"] == 300.0
        assert item["livraisons"][0]["nombreLivraisons"] == 2

    async def test_list_mensuelles_batiments_mode_sums_building_rates(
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
        await _add_livraison(integration_db_session, pdl, date(2025, 1, 15), 1000.0)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 60.0
        assert item["livraisons"][0]["quantite"] == 600.0

    async def test_list_mensuelles_cost_null_unless_a_delivery_has_one(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A month without any cost is null; a mixed month sums the recorded costs."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=50
        )
        # January: no cost at all
        await _add_livraison(
            integration_db_session, pdl, date(2025, 1, 10), 100.0, cout=None
        )
        await _add_livraison(
            integration_db_session, pdl, date(2025, 1, 20), 100.0, cout=None
        )
        # February: one delivery with a cost, one without
        await _add_livraison(
            integration_db_session, pdl, date(2025, 2, 10), 100.0, cout=None
        )
        await _add_livraison(
            integration_db_session, pdl, date(2025, 2, 20), 100.0, cout=150.0
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        livraisons = response.json()["items"][0]["livraisons"]
        assert _brut(livraisons) == [
            {
                "annee": 2025,
                "mois": 1,
                "quantite": 100.0,
                "quantiteKwh": 997.0,
                "cout": None,
                "nombreLivraisons": 2,
            },
            {
                "annee": 2025,
                "mois": 2,
                "quantite": 100.0,
                "quantiteKwh": 997.0,
                "cout": 75.0,
                "nombreLivraisons": 2,
            },
        ]
        assert "stockAvantLivraison" not in livraisons[0]

    async def test_list_mensuelles_annee_filter_keeps_only_that_year(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` keeps only the months of that year."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await _add_livraison(integration_db_session, pdl, date(2024, 12, 31), 100.0)
        await _add_livraison(integration_db_session, pdl, date(2025, 1, 1), 200.0)
        await _add_livraison(integration_db_session, pdl, date(2025, 12, 31), 300.0)
        await _add_livraison(integration_db_session, pdl, date(2026, 1, 1), 400.0)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            _url(site.id), params={"annee": 2025}
        )

        assert response.status_code == 200
        livraisons = response.json()["items"][0]["livraisons"]
        assert [(m["annee"], m["mois"], m["quantite"]) for m in livraisons] == [
            (2025, 1, 200.0),
            (2025, 12, 300.0),
        ]

    async def test_list_mensuelles_orders_months_ascending(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Months come sorted by year then month ascending, whatever the insert order."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await _add_livraison(integration_db_session, pdl, date(2025, 3, 10), 100.0)
        await _add_livraison(integration_db_session, pdl, date(2024, 6, 1), 200.0)
        await _add_livraison(integration_db_session, pdl, date(2025, 9, 20), 300.0)
        await _add_livraison(integration_db_session, pdl, date(2025, 3, 25), 100.0)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        livraisons = response.json()["items"][0]["livraisons"]
        assert [(m["annee"], m["mois"], m["nombreLivraisons"]) for m in livraisons] == [
            (2024, 6, 1),
            (2025, 3, 2),
            (2025, 9, 1),
        ]

    async def test_list_mensuelles_excludes_network_pdl(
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

    async def test_list_mensuelles_pdl_on_other_site_not_returned(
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

    async def test_list_mensuelles_rate_zero_lists_pdl_with_zero_quantities(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL attached at 0 % is listed with zero quantities but real counts."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        pdl = livraison_site_hierarchy["pdl"]
        site = livraison_site_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=0
        )
        await _add_livraison(
            integration_db_session, pdl, date(2025, 1, 15), 1000.0, cout=500.0
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 0.0
        assert _brut(item["livraisons"]) == [
            {
                "annee": 2025,
                "mois": 1,
                "quantite": 0.0,
                "quantiteKwh": 0.0,
                "cout": 0.0,
                "nombreLivraisons": 1,
            }
        ]

    async def test_list_mensuelles_pdl_without_deliveries_has_empty_list(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An attached PDL without any delivery is listed with an empty list."""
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
        assert data["items"][0]["livraisons"] == []

    async def test_list_mensuelles_site_without_distribution_returns_empty(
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

    async def test_list_mensuelles_orders_pdls_by_type_then_identifier(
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

    async def test_list_mensuelles_access_denied_returns_404(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
    ):
        """Without a role on the OP the site is hidden (404, not 403)."""
        site = livraison_site_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 404

    async def test_list_mensuelles_unknown_site_returns_404(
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

    async def test_list_mensuelles_annee_below_2020_returns_422(
        self,
        livraison_site_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` must be >= 2020."""
        await grant_editor_role(
            integration_db_session, livraison_site_hierarchy, new_user
        )
        site = livraison_site_hierarchy["site"]

        response = await authenticated_async_client.get(
            _url(site.id), params={"annee": 2019}
        )

        assert response.status_code == 422
