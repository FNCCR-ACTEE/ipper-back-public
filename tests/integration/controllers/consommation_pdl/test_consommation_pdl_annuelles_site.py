"""Integration tests for GET /sites/{site_id}/consommations-pdl/annuelles."""

from datetime import date
from uuid import uuid4

from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES
from app.enums.role import RoleEnum

from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_pdl import (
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
    return build_api_url(f"sites/{site_id}/consommations-pdl/annuelles")


def _pdl_url() -> str:
    return build_api_url("consommations-pdl/annuelles")


async def _grant_role(session, hierarchy, user):
    await UserRoleFactory.create(
        session=session,
        organisme_public=hierarchy["op"],
        user=user,
        role=RoleEnum.editor,
    )


async def _add_months(session, pdl, annee: int, values: dict[int, float]):
    for mois, consommation in values.items():
        await ConsommationPDLFactory.create(
            session=session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=annee,
            mois=mois,
            consommation=consommation,
        )


def _by_year(item: dict) -> dict[int, dict]:
    return {a["annee"]: a for a in item["agregations"]}


def _brut(agregation: dict) -> dict:
    """Raw view of an annual aggregation: the climatic adjustment and the kWh conversion have their own tests."""
    return {
        k: v
        for k, v in agregation.items()
        if k
        not in ("quantiteKwh", "quantiteAjustee", "quantiteKwhAjustee", "ajustement")
    }


class TestListConsommationsPDLAnnuellesBySite:
    """Tests for GET /sites/{site_id}/consommations-pdl/annuelles."""

    async def test_list_annuelles_sites_mode_prorates_by_rate(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A 70/30 PDL yields 70 % of its yearly total on site A, 30 % on B."""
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
        await _add_months(integration_db_session, pdl, 2024, {1: 1000.0, 2: 234.56})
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
        assert _by_year(item)[2024]["quantite"] == 864.19

        response = await authenticated_async_client.get(_url(site_b.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 30.0
        assert _by_year(item)[2024]["quantite"] == 370.37

    async def test_list_annuelles_batiments_mode_sums_building_rates(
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
        await _add_months(integration_db_session, pdl, 2024, {1: 1234.56})
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 60.0
        assert _by_year(item)[2024]["quantite"] == 740.74

    async def test_list_annuelles_year_window_matches_pdl_view(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """At 100 % the site view equals GET /consommations-pdl/annuelles."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=100
        )
        await _add_months(integration_db_session, pdl, 2024, {1: 100.0, 2: 200.5})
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

    async def test_list_annuelles_statut_and_months_do_not_depend_on_rate(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Statuses and month detail describe the PDL; only quantities are prorated."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=50
        )
        # 2024: every month filled, March in unresolved conflict (manual wins)
        await _add_months(
            integration_db_session,
            pdl,
            2024,
            {m: 100.0 for m in range(1, 13) if m != 3},
        )
        await ConsommationPDLConflitFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2024,
            mois=3,
            consommation=100.0,
            consommation_api=130.0,
        )
        # 2023: only January filled
        await _add_months(integration_db_session, pdl, 2023, {1: 100.0})
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        by_year = _by_year(response.json()["items"][0])
        assert _brut(by_year[2024]) == {
            "annee": 2024,
            "quantite": 600.0,
            "statut": "conflit",
            "moisManquants": [],
            "moisEnConflit": [3],
        }
        assert _brut(by_year[2023]) == {
            "annee": 2023,
            "quantite": 50.0,
            "statut": "donnee_manquante",
            "moisManquants": list(range(2, 13)),
            "moisEnConflit": [],
        }

    async def test_list_annuelles_rate_zero_keeps_real_statuses(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A PDL attached at 0 % is listed with zero quantities but real statuses."""
        await _grant_role(integration_db_session, consommation_pdl_hierarchy, new_user)
        pdl = consommation_pdl_hierarchy["pdl"]
        site = consommation_pdl_hierarchy["site"]
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=pdl, site=site, percentage=0
        )
        await _add_months(
            integration_db_session, pdl, 2024, {m: 100.0 for m in range(1, 13)}
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["tauxAffectation"] == 0.0
        assert _by_year(item)[2024]["quantite"] == 0.0
        assert _by_year(item)[2024]["statut"] == "renseignee"

    async def test_list_annuelles_pdl_without_rows_exposes_missing_years(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An attached PDL without any row still exposes the whole year window."""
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
        agregations = data["items"][0]["agregations"]
        assert [a["annee"] for a in agregations] == list(
            range(ANNEE_DEBUT_AGREGATIONS_ANNUELLES, date.today().year + 1)
        )
        assert {a["quantite"] for a in agregations} == {0.0}
        assert {a["statut"] for a in agregations} == {"donnee_manquante"}

    async def test_list_annuelles_pdl_on_other_site_not_returned(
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

    async def test_list_annuelles_excludes_off_network_pdl(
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

    async def test_list_annuelles_site_without_distribution_returns_empty(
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

    async def test_list_annuelles_orders_pdls_by_type_then_identifier(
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

    async def test_list_annuelles_access_denied_returns_404(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
    ):
        """Without a role on the OP the site is hidden (404, not 403)."""
        site = consommation_pdl_hierarchy["site"]

        response = await authenticated_async_client.get(_url(site.id))

        assert response.status_code == 404

    async def test_list_annuelles_unknown_site_returns_404(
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
