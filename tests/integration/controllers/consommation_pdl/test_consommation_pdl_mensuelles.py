"""Integration tests for GET /sites/{site_id}/consommations-pdl/mensuelles."""

from uuid import uuid4

from app.enums.role import RoleEnum

from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLConflitFactory,
    ConsommationPDLFactory,
)
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.pdl import PDLGazNaturelFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


def _url(site_id) -> str:
    return build_api_url(f"sites/{site_id}/consommations-pdl/mensuelles")


async def _grant_role(session, hierarchy, user):
    await UserRoleFactory.create(
        session=session,
        organisme_public=hierarchy["op"],
        user=user,
        role=RoleEnum.editor,
    )


def _brut(consommations: list[dict]) -> list[dict]:
    """Raw view of the prorated months: the climatic adjustment and the kWh conversion have their own tests."""
    return [
        {
            k: v
            for k, v in c.items()
            if k
            not in (
                "quantiteKwh",
                "quantiteKwhAjustee",
                "quantiteAjustee",
                "periodicite",
                "consommationAjustee",
                "ajustement",
            )
        }
        for c in consommations
    ]


class TestListConsommationsPDLMensuelles:
    """Tests for GET /sites/{site_id}/consommations-pdl/mensuelles."""

    async def test_list_mensuelles_sites_mode_prorates_by_rate(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A 70/30 PDL returns 70 % of its value on site A and 30 % on site B."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site_a = consommation_pdl_hierarchy["site"]
        site_b = await SiteFactory.create(
            session=integration_db_session, op_id=consommation_pdl_hierarchy["op"].id
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_a, percentage=70
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site_b, percentage=30
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=1,
            consommation=1234.56,
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site_a.id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        item = data["items"][0]
        assert item["pdlId"] == str(pdl.id)
        assert item["pdlIdentifier"] == pdl.pdl_identifier
        assert item["typeEnergie"] == "electricite"
        assert item["unit"] == "kwh"
        assert item["tauxAffectation"] == 70.0
        assert _brut(item["consommations"]) == [
            {"annee": 2025, "mois": 1, "quantite": 864.19, "statut": "manuelle"}
        ]

        response = await authenticated_async_client.get(_url(site_b.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 30.0
        assert item["consommations"][0]["quantite"] == 370.37

    async def test_list_mensuelles_batiments_mode_sums_building_rates(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """In batiments mode the site rate is the sum of its buildings' rates."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        bat_a = await BatimentFactory.create(session=integration_db_session, site=site)
        bat_b = await BatimentFactory.create(session=integration_db_session, site=site)
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_a, percentage=40
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=pdl, batiment=bat_b, percentage=20
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=1,
            consommation=1234.56,
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        item = data["items"][0]
        assert item["tauxAffectation"] == 60.0
        assert item["consommations"][0]["quantite"] == 740.74

    async def test_list_mensuelles_pdl_on_other_site_not_returned(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL attached only to another site of the OP is not listed."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        op = consommation_pdl_hierarchy["op"]
        pdl = consommation_pdl_hierarchy["pdl"]
        site_a = consommation_pdl_hierarchy["site"]
        site_b = await SiteFactory.create(session=integration_db_session, op_id=op.id)
        other_pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session, op=op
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

    async def test_list_mensuelles_excludes_off_network_pdl(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An off-network PDL attached to the site is excluded (deliveries only)."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        op = consommation_pdl_hierarchy["op"]
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        off_network = await PDLOffNetworkFactory.create(
            session=integration_db_session, op=op, type_energie="fioul_domestique"
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=off_network, site=site, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert [item["pdlId"] for item in response.json()["items"]] == [str(pdl.id)]

    async def test_list_mensuelles_annee_filter_keeps_only_that_year(
        self,
        consommation_pdl_with_multi_year_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` keeps the year's months; without it every month is returned."""
        hierarchy = consommation_pdl_with_multi_year_data
        await _grant_role(integration_db_session, hierarchy, new_user)
        pdl = hierarchy["pdl"]
        site = hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            _url(site.id), params={"annee": 2025}
        )

        assert response.status_code == 200
        months = response.json()["items"][0]["consommations"]
        assert [(m["annee"], m["mois"], m["quantite"]) for m in months] == [
            (2025, 2, 1100.0),
            (2025, 3, 950.0),
        ]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        months = response.json()["items"][0]["consommations"]
        assert [(m["annee"], m["mois"]) for m in months] == [
            (2024, 12),
            (2025, 2),
            (2025, 3),
        ]

    async def test_list_mensuelles_exposes_row_statut(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Each month carries the derived statut and prorates its effective value."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=50
        )
        # Jan: unresolved conflict → manual value wins
        await ConsommationPDLConflitFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=1,
            consommation=1000.0,
            consommation_api=1300.0,
        )
        # Feb: API-only row
        await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=2,
            consommation_api=1250.0,
        )
        # Mar: arbitrated in favour of the API value
        await ConsommationPDLAvecAPIFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
            consommation=900.0,
            consommation_api=1100.0,
            source_retenue="api",
        )
        # Apr: plain manual entry
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=4,
            consommation=800.0,
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert _brut(response.json()["items"][0]["consommations"]) == [
            {"annee": 2025, "mois": 1, "quantite": 500.0, "statut": "conflit"},
            {"annee": 2025, "mois": 2, "quantite": 625.0, "statut": "api"},
            {"annee": 2025, "mois": 3, "quantite": 550.0, "statut": "api"},
            {"annee": 2025, "mois": 4, "quantite": 400.0, "statut": "manuelle"},
        ]

    async def test_list_mensuelles_rate_zero_lists_pdl_with_zero_quantities(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL attached at 0 % is still listed, with zero quantities."""
        hierarchy = consommation_pdl_with_data
        await _grant_role(integration_db_session, hierarchy, new_user)
        pdl = hierarchy["pdl"]
        site = hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=0
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 0.0
        assert [m["quantite"] for m in item["consommations"]] == [0.0, 0.0]

    async def test_list_mensuelles_pdl_without_rows_has_empty_consommations(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An attached PDL without any consumption row comes back with no month."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert data["items"][0]["consommations"] == []

    async def test_list_mensuelles_site_without_distribution_returns_empty(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A site with no attached network PDL returns an empty list."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        site = consommation_pdl_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_list_mensuelles_orders_pdls_by_type_then_identifier(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """PDLs are sorted by energy type then identifier."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        op = consommation_pdl_hierarchy["op"]
        elec = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        gaz = await PDLGazNaturelFactory.create(
            session=integration_db_session, op=op, type_energie="gaz_naturel"
        )
        for pdl in (gaz, elec):
            await DistributionPDLSitesFactory.create(
                session=integration_db_session, pdl=pdl, site=site, percentage=100
            )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        assert [item["typeEnergie"] for item in response.json()["items"]] == [
            "electricite",
            "gaz_naturel",
        ]

    async def test_list_mensuelles_access_denied_returns_404(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
    ):
        """Without a role on the OP the site is hidden (404, not 403)."""
        site = consommation_pdl_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 404

    async def test_list_mensuelles_unknown_site_returns_404(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An unknown site id is a 404."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)

        response = await authenticated_async_client.get(_url(uuid4()))

        assert response.status_code == 404

    async def test_list_mensuelles_annee_below_2020_returns_422(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` must be >= 2020."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        site = consommation_pdl_hierarchy["site"]

        response = await authenticated_async_client.get(
            _url(site.id), params={"annee": 2019}
        )

        assert response.status_code == 422
