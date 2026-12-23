"""Integration tests for the climate-adjusted values of the site views."""

from datetime import date

from sqlalchemy import text

from app.enums.usage_batiment import UsageBatimentEnum
from app.services.ajustement_climatique import compute_site_factors
from app.services.site_climat_job import site_climat_lock

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.station_meteo import (
    DjuMensuelFactory,
    DjuNormaleFactory,
    StationMeteoFactory,
)
from tests.integration.controllers.site_consommation.conftest import (
    grant_editor_role,
)
from tests.utils import build_api_url


async def _station_plus_douce(session):
    """A station 25 % milder than its normal in 2024 (complete months) and
    incomplete in 2025: factor 1,1884 for a school."""
    station = await StationMeteoFactory.create(session=session)
    for mois in range(1, 13):
        await DjuNormaleFactory.create(
            session=session, station=station, mois=mois, djch=200.0, djfr=0.0
        )
        await DjuMensuelFactory.create(
            session=session,
            station=station,
            annee=2024,
            mois=mois,
            djch=160.0,
            djfr=0.0,
        )
    await DjuMensuelFactory.create(
        session=session,
        station=station,
        annee=2025,
        mois=1,
        djch=100.0,
        est_complet=False,
    )
    return station


async def _ecole(session, hierarchy):
    site = hierarchy["site"]
    site.usage_principal = UsageBatimentEnum.ecole
    site.station_meteo_id = (await _station_plus_douce(session)).numero_poste
    return site


async def _livraison_fioul(session, hierarchy, site):
    await DistributionPDLSitesFactory.create(
        session=session, pdl=hierarchy["fioul"], site=site, percentage=100
    )
    await LivraisonFactory.create(
        session=session,
        pdl=hierarchy["fioul"],
        pdl_id=hierarchy["fioul"].id,
        date_livraison=date(2024, 3, 10),
        quantite_livree=1000.0,
        unit="litre",
    )


async def _seed(session, hierarchy):
    """Elec PDL at 50 % and fioul PDL at 100 % on the school site."""
    site = await _ecole(session, hierarchy)
    await DistributionPDLSitesFactory.create(
        session=session, pdl=hierarchy["elec"], site=site, percentage=50
    )
    for annee, mois, valeur in ((2024, 1, 1000.0), (2024, 2, 1000.0), (2025, 1, 500.0)):
        await ConsommationPDLFactory.create(
            session=session,
            pdl=hierarchy["elec"],
            pdl_id=hierarchy["elec"].id,
            annee=annee,
            mois=mois,
            consommation=valeur,
        )
    await _livraison_fioul(session, hierarchy, site)
    await compute_site_factors(session, site.id)
    await session.commit()


async def _seed_fioul_seul(session, hierarchy):
    """The school site heated with fuel oil alone: no network PDL at all."""
    site = await _ecole(session, hierarchy)
    await _livraison_fioul(session, hierarchy, site)
    await compute_site_factors(session, site.id)
    await session.commit()


class TestSiteViewsWithAdjustment:
    async def test_monthly_view_exposes_adjusted_values_and_reasons(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a site with factors for 2024 and an incomplete 2025 month
        WHEN the monthly site view is read
        THEN 2024 months carry brute × facteur and 2025 says the period is incomplete."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed(integration_db_session, h)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{h['site'].id}/consommations-pdl/mensuelles")
        )

        assert response.status_code == 200
        [pdl] = response.json()["items"]
        by_period = {(c["annee"], c["mois"]): c for c in pdl["consommations"]}
        janvier = by_period[(2024, 1)]
        # facteur = 1 + 1 × min(1, 0,000314 × 2 400) × 0,25 = 1,1884
        assert janvier["quantite"] == 500.0
        assert janvier["consommationAjustee"] == 594.2
        assert janvier["ajustement"]["facteur"] == 1.1884
        assert janvier["ajustement"]["stationMeteoId"] is not None
        assert janvier["ajustement"]["djuChauffageReel"] == 160.0
        assert janvier["ajustement"]["djuChauffageNormale"] == 200.0
        assert janvier["periodicite"] == "mensuelle"
        incomplet = by_period[(2025, 1)]
        assert incomplet["consommationAjustee"] is None
        assert incomplet["ajustement"]["motifAbsence"] == "periode_incomplete"

    async def test_annual_view_sums_the_adjusted_months(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN two complete 2024 months
        WHEN the annual site view is read
        THEN the adjusted total is the sum of the adjusted months."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed(integration_db_session, h)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{h['site'].id}/consommations-pdl/annuelles")
        )

        assert response.status_code == 200
        [pdl] = response.json()["items"]
        annee_2024 = next(a for a in pdl["agregations"] if a["annee"] == 2024)
        assert annee_2024["quantite"] == 1000.0
        assert annee_2024["quantiteAjustee"] == 1188.4
        assert annee_2024["ajustement"]["facteur"] == 1.1884
        assert annee_2024["ajustement"]["djuChauffageNormale"] == 2400.0
        annee_2025 = next(a for a in pdl["agregations"] if a["annee"] == 2025)
        assert annee_2025["quantiteAjustee"] is None

    async def test_site_without_station_explains_the_absence(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a site without weather station
        WHEN the monthly site view is read
        THEN values have no adjusted twin and the block says site_sans_station."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=h["elec"],
            site=h["site"],
            percentage=100,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=h["elec"],
            pdl_id=h["elec"].id,
            annee=2024,
            mois=1,
            consommation=100.0,
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{h['site'].id}/consommations-pdl/mensuelles")
        )

        [pdl] = response.json()["items"]
        [janvier] = pdl["consommations"]
        assert janvier["consommationAjustee"] is None
        assert janvier["ajustement"]["motifAbsence"] == "site_sans_station"

    async def test_pending_refresh_is_told_instead_of_a_stale_reason(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a site without weather station whose climatic refresh job is
        waiting in procrastinate_jobs
        WHEN the monthly site view is read
        THEN the block says recalcul_en_cours, not site_sans_station, with the
        flag set and no adjusted share (site view)."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=h["elec"],
            site=h["site"],
            percentage=100,
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=h["elec"],
            pdl_id=h["elec"].id,
            annee=2024,
            mois=1,
            consommation=100.0,
        )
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
                "lock": site_climat_lock(h["site"].id),
                "args": f'{{"site_id": "{h["site"].id}", "relocate": true}}',
            },
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{h['site'].id}/consommations-pdl/mensuelles")
        )

        [pdl] = response.json()["items"]
        [janvier] = pdl["consommations"]
        assert janvier["consommationAjustee"] is None
        assert janvier["ajustement"]["motifAbsence"] == "recalcul_en_cours"
        assert janvier["ajustement"]["recalculEnCours"] is True
        assert janvier["ajustement"]["partAjustee"] is None
        assert janvier["ajustement"]["sitesNonAjustes"] is None

    async def test_grouped_view_adjusts_deliveries_by_their_month_and_kwh(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a 1 000 L fioul delivery in March 2024 on a site whose 2024 factor is 1,1884
        WHEN the grouped site view is read
        THEN the off-network item carries quantiteAjustee = 1 188,4 and
        quantiteKwhAjustee = 9 970 × 1,1884 on the month and on the year, and the
        electricity item carries quantiteKwhAjustee = consommationAjustee (rate 1)."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed(integration_db_session, h)

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{h['site'].id}/consommations")
        )

        assert response.status_code == 200, response.content
        elec, fioul = response.json()["items"]
        [mars] = fioul["mensuelles"]
        assert (mars["quantite"], mars["quantiteKwh"]) == (1000.0, 9970.0)
        assert mars["quantiteAjustee"] == 1188.4
        assert mars["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert mars["ajustement"]["facteur"] == 1.1884
        annee_2024 = next(a for a in fioul["annuelles"] if a["annee"] == 2024)
        assert annee_2024["quantiteAjustee"] == 1188.4
        assert annee_2024["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert annee_2024["ajustement"]["facteur"] == 1.1884
        annee_2025 = next(a for a in fioul["annuelles"] if a["annee"] == 2025)
        assert annee_2025["nombreLivraisons"] == 0
        assert (annee_2025["quantiteAjustee"], annee_2025["quantiteKwhAjustee"]) == (
            0.0,
            0.0,
        )

        janvier = next(
            c for c in elec["mensuelles"] if (c["annee"], c["mois"]) == (2024, 1)
        )
        assert janvier["quantiteKwhAjustee"] == janvier["consommationAjustee"] == 594.2

    async def test_fuel_only_site_is_adjusted_on_the_grouped_view_and_the_totals(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a site whose only PDL is a fioul one (no network PDL), delivered
        1 000 L in March 2024, with factors computed for 2024
        WHEN the grouped view and the annual totals are read
        THEN the delivery is adjusted like on the dedicated delivery views and
        the site total carries quantiteKwhAjustee with complet = true."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed_fioul_seul(integration_db_session, h)
        site_id = h["site"].id

        groupee = await authenticated_async_client.get(
            build_api_url(f"sites/{site_id}/consommations")
        )
        totaux = await authenticated_async_client.get(
            build_api_url(f"sites/{site_id}/consommations/totaux-annuels")
        )

        assert groupee.status_code == 200, groupee.content
        [fioul] = groupee.json()["items"]
        [mars] = fioul["mensuelles"]
        assert mars["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert mars["ajustement"]["facteur"] == 1.1884
        annee_2024 = next(a for a in fioul["annuelles"] if a["annee"] == 2024)
        assert annee_2024["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert annee_2024["ajustement"]["stationMeteoId"] is not None

        assert totaux.status_code == 200, totaux.content
        total_2024 = next(t for t in totaux.json()["items"] if t["annee"] == 2024)
        assert total_2024["quantiteKwh"] == 9970.0
        assert total_2024["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert total_2024["complet"] is True
        [par_energie] = total_2024["parEnergie"]
        assert par_energie["typeEnergie"] == "fioul_domestique"

    async def test_delivery_rows_are_adjusted_too(
        self,
        site_consommation_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN the same seeded delivery
        WHEN the deliveries of the PDL are listed
        THEN the row carries quantiteAjustee, quantiteKwhAjustee and the block."""
        h = site_consommation_hierarchy
        await grant_editor_role(integration_db_session, h, new_user)
        await _seed(integration_db_session, h)

        response = await authenticated_async_client.get(
            build_api_url("livraisons-pdl"), params={"pdlId": str(h["fioul"].id)}
        )

        assert response.status_code == 200, response.content
        [row] = response.json()["items"]
        assert row["quantiteAjustee"] == 1188.4
        assert row["quantiteKwhAjustee"] == round(9970.0 * 1.1884, 2)
        assert row["ajustement"]["facteur"] == 1.1884
