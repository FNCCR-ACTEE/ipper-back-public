"""Integration tests for GET /sites/{site_id}/consommations."""

from datetime import date
from uuid import uuid4

from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.pdl import PDLGazNaturelFactory
from tests.integration.controllers.site_consommation.conftest import (
    grant_editor_role,
)
from tests.utils import build_api_url


_CLIMAT_KEYS = ("quantiteAjustee", "quantiteKwhAjustee", "ajustement")


def _sans_ajustement(lignes: list[dict]) -> list[dict]:
    """Lines without the climatic adjustment keys, which have their own tests."""
    return [
        {k: v for k, v in ligne.items() if k not in _CLIMAT_KEYS} for ligne in lignes
    ]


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


def _totaux_url(site_id) -> str:
    return build_api_url(f"sites/{site_id}/consommations/totaux-annuels")


def _url(site_id) -> str:
    return build_api_url(f"sites/{site_id}/consommations")


def _site_view_url(site_id, view: str) -> str:
    return build_api_url(f"sites/{site_id}/{view}")


async def _attach(session, pdl, site, percentage):
    await DistributionPDLSitesFactory.create(
        session=session, pdl=pdl, site=site, percentage=percentage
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


async def _add_livraisons(session, pdl, jours: dict[date, float]):
    for jour, quantite in jours.items():
        await LivraisonFactory.create(
            session=session,
            pdl=pdl,
            pdl_id=pdl.id,
            date_livraison=jour,
            quantite_livree=quantite,
            unit="litre",
            cout=None,
        )


async def _seed_mixed_site(session, hierarchy, taux_elec=70, taux_fioul=100):
    """Attach both PDLs to the site with some data in 2024 and 2025."""
    site = hierarchy["site"]
    await _attach(session, hierarchy["elec"], site, taux_elec)
    await _attach(session, hierarchy["fioul"], site, taux_fioul)
    await _add_months(session, hierarchy["elec"], 2024, {1: 1000.0, 2: 234.56})
    await _add_months(session, hierarchy["elec"], 2025, {1: 500.0})
    await _add_livraisons(
        session,
        hierarchy["fioul"],
        {date(2024, 3, 10): 1000.0, date(2024, 3, 25): 234.56, date(2025, 6, 1): 800.0},
    )
    await session.commit()


class TestListConsommationsBySite:
    """Tests for GET /sites/{site_id}/consommations."""

    async def test_mixed_site_returns_one_discriminated_item_per_pdl(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A network and an off-network PDL come back with their own shape."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_mixed_site(integration_db_session, h)

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        elec, fioul = data["items"]

        assert elec["pdlId"] == str(h["elec"].id)
        assert elec["energyClass"] == "electricite"
        assert elec["typeEnergie"] == "electricite"
        assert elec["unit"] == "kwh"
        assert elec["tauxAffectation"] == 70.0
        assert _brut(elec["mensuelles"]) == [
            {"annee": 2024, "mois": 1, "quantite": 700.0, "statut": "manuelle"},
            {"annee": 2024, "mois": 2, "quantite": 164.19, "statut": "manuelle"},
            {"annee": 2025, "mois": 1, "quantite": 350.0, "statut": "manuelle"},
        ]
        by_year = {a["annee"]: a for a in elec["annuelles"]}
        assert by_year[2024]["quantite"] == 864.19
        assert by_year[2024]["statut"] == "donnee_manquante"
        assert by_year[2024]["moisManquants"] == list(range(3, 13))

        assert fioul["pdlId"] == str(h["fioul"].id)
        assert fioul["energyClass"] == "hors_reseau"
        assert fioul["typeEnergie"] == "fioul_domestique"
        assert fioul["unit"] == "litre"
        assert fioul["tauxAffectation"] == 100.0
        assert _sans_ajustement(fioul["mensuelles"]) == [
            {
                "annee": 2024,
                "mois": 3,
                "quantite": 1234.56,
                "quantiteKwh": 12308.56,
                "cout": None,
                "nombreLivraisons": 2,
            },
            {
                "annee": 2025,
                "mois": 6,
                "quantite": 800.0,
                "quantiteKwh": 7976.0,
                "cout": None,
                "nombreLivraisons": 1,
            },
        ]
        by_year = {a["annee"]: a for a in _sans_ajustement(fioul["annuelles"])}
        assert by_year[2024] == {
            "annee": 2024,
            "quantite": 1234.56,
            "quantiteKwh": 12308.56,
            "statut": "renseignee",
            "nombreLivraisons": 2,
        }

    async def test_values_equal_the_four_dedicated_site_views(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """The grouped view is a strict composition of the dedicated views."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_mixed_site(integration_db_session, h, taux_elec=33, taux_fioul=50)
        site_id = h["site"].id

        grouped = await authenticated_async_client.get(_url(site_id))
        conso_m = await authenticated_async_client.get(
            _site_view_url(site_id, "consommations-pdl/mensuelles")
        )
        conso_a = await authenticated_async_client.get(
            _site_view_url(site_id, "consommations-pdl/annuelles")
        )
        livr_m = await authenticated_async_client.get(
            _site_view_url(site_id, "livraisons-pdl/mensuelles")
        )
        livr_a = await authenticated_async_client.get(
            _site_view_url(site_id, "livraisons-pdl/annuelles")
        )

        for r in (grouped, conso_m, conso_a, livr_m, livr_a):
            assert r.status_code == 200
        elec, fioul = grouped.json()["items"]
        assert elec["tauxAffectation"] == conso_m.json()["items"][0]["tauxAffectation"]
        assert elec["mensuelles"] == conso_m.json()["items"][0]["consommations"]
        assert elec["annuelles"] == conso_a.json()["items"][0]["agregations"]
        assert fioul["tauxAffectation"] == livr_m.json()["items"][0]["tauxAffectation"]
        assert fioul["mensuelles"] == livr_m.json()["items"][0]["livraisons"]
        assert fioul["annuelles"] == livr_a.json()["items"][0]["agregations"]

    async def test_annee_filters_mensuelles_but_not_annuelles(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` narrows the monthly views only; the annual window is complete."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_mixed_site(integration_db_session, h)

        response = await authenticated_async_client.get(
            _url(h["site"].id), params={"annee": 2025}
        )

        assert response.status_code == 200
        elec, fioul = response.json()["items"]
        assert [(m["annee"], m["mois"]) for m in elec["mensuelles"]] == [(2025, 1)]
        assert [(m["annee"], m["mois"]) for m in fioul["mensuelles"]] == [(2025, 6)]
        expected_years = list(
            range(ANNEE_DEBUT_AGREGATIONS_ANNUELLES, date.today().year + 1)
        )
        assert [a["annee"] for a in elec["annuelles"]] == expected_years
        assert [a["annee"] for a in fioul["annuelles"]] == expected_years
        assert {a["annee"]: a["quantite"] for a in elec["annuelles"]}[2024] == 864.19
        assert {a["annee"]: a["quantite"] for a in fioul["annuelles"]}[2024] == 1234.56

    async def test_site_with_only_network_pdl(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An off-network PDL of the OP not attached to the site is not listed."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _attach(integration_db_session, h["elec"], h["site"], 100)
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200
        items = response.json()["items"]
        assert [(i["pdlId"], i["energyClass"]) for i in items] == [
            (str(h["elec"].id), "electricite")
        ]
        assert items[0]["mensuelles"] == []
        assert {a["statut"] for a in items[0]["annuelles"]} == {"donnee_manquante"}

    async def test_site_with_only_off_network_pdl(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A network PDL of the OP not attached to the site is not listed."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _attach(integration_db_session, h["fioul"], h["site"], 0)
        await _add_livraisons(
            integration_db_session, h["fioul"], {date(2024, 3, 10): 1000.0}
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200
        items = response.json()["items"]
        assert [(i["pdlId"], i["energyClass"]) for i in items] == [
            (str(h["fioul"].id), "hors_reseau")
        ]
        assert items[0]["tauxAffectation"] == 0.0
        assert items[0]["mensuelles"][0]["quantite"] == 0.0
        assert items[0]["mensuelles"][0]["nombreLivraisons"] == 1

    async def test_site_without_distribution_returns_empty(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A site with no attached PDL returns an empty list."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_access_denied_returns_404(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
    ):
        """Without a role on the OP the site is hidden (404, not 403)."""
        response = await authenticated_async_client.get(
            _url(site_consommation_hierarchy["site"].id)
        )

        assert response.status_code == 404

    async def test_unknown_site_returns_404(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """An unknown site id is a 404."""
        await grant_editor_role(
            integration_db_session, site_consommation_hierarchy, new_user
        )

        response = await authenticated_async_client.get(_url(uuid4()))

        assert response.status_code == 404

    async def test_annee_below_2020_returns_422(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """`annee` must be >= 2020."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)

        response = await authenticated_async_client.get(
            _url(h["site"].id), params={"annee": 2019}
        )

        assert response.status_code == 422


class TestQuantiteKwhBySite:
    """quantiteKwh on the grouped view: each PDL converted with its own rate."""

    async def test_each_item_carries_its_kwh_of_final_energy(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN an electricity PDL at 70 % (rate 1) and a fioul PDL in litres at 100 % (rate 9,97)
        WHEN the grouped view is listed
        THEN every monthly and annual line carries quantiteKwh = quantite × rate
        """
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_mixed_site(integration_db_session, h)

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200, response.content
        elec, fioul = response.json()["items"]

        assert [(m["quantite"], m["quantiteKwh"]) for m in elec["mensuelles"]] == [
            (700.0, 700.0),
            (164.19, 164.19),
            (350.0, 350.0),
        ]
        assert {a["annee"]: a["quantiteKwh"] for a in elec["annuelles"]}[2024] == 864.19

        assert [(m["quantite"], m["quantiteKwh"]) for m in fioul["mensuelles"]] == [
            (1234.56, 12308.56),
            (800.0, 7976.0),
        ]
        by_year = {a["annee"]: a for a in fioul["annuelles"]}
        assert by_year[2024]["quantiteKwh"] == 12308.56
        assert by_year[2025]["quantiteKwh"] == 7976.0
        assert by_year[ANNEE_DEBUT_AGREGATIONS_ANNUELLES]["quantiteKwh"] == 0.0

    async def test_operat_gas_pdl_keeps_its_kwh(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN a network gas PDL imported from Operat (kWh already final) attached at 100 %
        WHEN the grouped view is listed
        THEN its lines carry quantiteKwh = quantite, the 0,90 rate is not applied
        """
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        gaz = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=h["op"],
            type_energie="gaz_naturel",
            custom_identifier="PDL_GAZ_OPERAT",
            source="operat",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=gaz, site=h["site"], percentage=100
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=gaz,
            pdl_id=gaz.id,
            annee=2024,
            mois=1,
            consommation=1000.0,
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(_url(h["site"].id))

        assert response.status_code == 200, response.content
        (gaz_item,) = [
            i for i in response.json()["items"] if i["typeEnergie"] == "gaz_naturel"
        ]
        assert [(m["quantite"], m["quantiteKwh"]) for m in gaz_item["mensuelles"]] == [
            (1000.0, 1000.0)
        ]
        assert {a["annee"]: a["quantiteKwh"] for a in gaz_item["annuelles"]}[
            2024
        ] == 1000.0


class TestTotauxAnnuels:
    """Tests for GET /sites/{site_id}/consommations/totaux-annuels."""

    async def test_totals_sum_the_annual_kwh_of_every_pdl(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """
        GIVEN the mixed site (electricity at 70 %, fioul in litres at 100 %)
        WHEN the annual totals are listed
        THEN each year sums the kWh of both PDLs, the detail gives one line per
        energy, and the years are incomplete (electricity months are missing)
        """
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_mixed_site(integration_db_session, h)

        response = await authenticated_async_client.get(_totaux_url(h["site"].id))

        assert response.status_code == 200, response.content
        data = response.json()
        by_year = {t["annee"]: t for t in data["items"]}
        assert data["total"] == len(by_year)
        assert by_year[2024]["quantiteKwh"] == round(864.19 + 12308.56, 2)
        assert by_year[2024]["complet"] is False
        assert by_year[2024]["quantiteKwhAjustee"] is None
        assert by_year[2024]["parEnergie"] == [
            {
                "typeEnergie": "electricite",
                "nombrePdl": 1,
                "quantiteKwh": 864.19,
                "quantiteKwhAjustee": None,
            },
            {
                "typeEnergie": "fioul_domestique",
                "nombrePdl": 1,
                "quantiteKwh": 12308.56,
                "quantiteKwhAjustee": None,
            },
        ]
        assert by_year[2025]["quantiteKwh"] == round(350.0 + 7976.0, 2)
        assert by_year[ANNEE_DEBUT_AGREGATIONS_ANNUELLES]["quantiteKwh"] == 0.0

    async def test_site_without_pdl_has_no_total(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a site without attached PDL
        WHEN the annual totals are listed
        THEN the list is empty."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)

        response = await authenticated_async_client.get(_totaux_url(h["site"].id))

        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_totals_without_role_are_hidden(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
    ):
        """GIVEN no role on the OP
        WHEN the annual totals are listed
        THEN the site is hidden (404)."""
        h = site_consommation_hierarchy

        response = await authenticated_async_client.get(_totaux_url(h["site"].id))

        assert response.status_code == 404
