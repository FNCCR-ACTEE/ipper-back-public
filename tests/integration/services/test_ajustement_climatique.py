"""Integration tests for the climatic adjustment factors of a site."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, text

from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.ajustement_methode import AjustementMethodeEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.models import AjustementClimatique, Site
from app.services.ajustement_climatique import (
    compute_site_factors,
    facteurs_du_pdl,
    facteurs_du_site,
)
from app.services.site_climat_job import (
    site_climat_lock,
    site_climat_queueing_lock,
    sites_en_recalcul,
)

from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.station_meteo import (
    DjuMensuelFactory,
    DjuNormaleFactory,
    StationMeteoFactory,
)


NORMALE_DJCH = 200.0
REEL_DJCH = 160.0


async def _station_with_dju(session, annee=2024, mois_complets=12):
    """A station with a flat normal (200 DJch / month) and 2024 actuals
    (160 DJch / month, the last ``12 - mois_complets`` months incomplete)."""
    station = await StationMeteoFactory.create(session=session)
    for mois in range(1, 13):
        await DjuNormaleFactory.create(
            session=session, station=station, mois=mois, djch=NORMALE_DJCH, djfr=0.0
        )
        await DjuMensuelFactory.create(
            session=session,
            station=station,
            annee=annee,
            mois=mois,
            djch=REEL_DJCH,
            djfr=0.0,
            est_complet=mois <= mois_complets,
        )
    return station


async def _consumption(session, site, annee=2024):
    """One PDL distributed on the site with one consumption in ``annee``."""
    op = await OrganismePublicFactory.create(session=session)
    pdl = await PDLElectriciteFactory.create(session=session, op=op)
    await DistributionPDLSitesFactory.create(session=session, pdl=pdl, site=site)
    await ConsommationPDLFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=annee, mois=1
    )
    return pdl


async def _delivery(session, site, jour):
    """One off-network PDL distributed on the site with one delivery on ``jour``."""
    op = await OrganismePublicFactory.create(session=session)
    pdl = await PDLOffNetworkFactory.create(session=session, op=op, unit="litre")
    await DistributionPDLSitesFactory.create(session=session, pdl=pdl, site=site)
    await LivraisonFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, date_livraison=jour, unit="litre"
    )
    return pdl


async def _job_row(session, site_id, status, *, relocate=True):
    """A ``refresh_site_climat`` job of the site in ``procrastinate_jobs``, as
    the worker would find it: the deferred jobs of the tests go to the
    in-memory connector, so the table is fed by hand."""
    await session.execute(
        text(
            """
            INSERT INTO procrastinate_jobs
                (queue_name, task_name, lock, queueing_lock, args, status)
            VALUES
                ('site_climat', 'app.worker.tasks.site_climat.refresh_site_climat',
                 :lock, :queueing_lock, :args, :status)
            """
        ),
        {
            "lock": site_climat_lock(site_id),
            "queueing_lock": site_climat_queueing_lock(site_id, relocate=relocate),
            "args": f'{{"site_id": "{site_id}", "relocate": {str(relocate).lower()}}}',
            "status": status,
        },
    )


async def _rows(session, site_id):
    stmt = (
        select(AjustementClimatique)
        .where(AjustementClimatique.site_id == site_id)
        .order_by(AjustementClimatique.mois.nulls_last())
    )
    return list((await session.execute(stmt)).scalars())


@pytest.mark.asyncio
async def test_school_site_gets_thirteen_rows_per_year(integration_db_session):
    """GIVEN a school on a station with a full year of degree-days
    WHEN the factors are computed
    THEN twelve monthly rows and one annual row carry the decree formula."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(session=session, site=site, surface_plancher=1000.0)
    await BatimentFactory.create(
        session=session, site=site, surface_plancher=1000.0, est_chauffe_refroidi=False
    )
    await _consumption(session, site)

    count = await compute_site_factors(session, site.id)
    await session.commit()

    rows = await _rows(session, site.id)
    assert count == len(rows) == 13
    janvier, annuel = rows[0], rows[-1]
    # Gap: (200 − 160) / 160 = +25 %; heating share: 0,000314 × 2 400 = 0,7536;
    # half the floor area is heated.
    assert janvier.mois == 1 and annuel.mois is None
    assert janvier.ecart_chauffage == pytest.approx(0.25)
    assert janvier.part_chauffage == pytest.approx(0.7536)
    assert janvier.part_surface_chauffee == pytest.approx(0.5)
    assert janvier.facteur == pytest.approx(1 + 0.5 * 0.7536 * 0.25, abs=1e-5)
    assert annuel.facteur == pytest.approx(janvier.facteur, abs=1e-5)
    assert annuel.est_complet is True
    assert janvier.methode == "calcul_dju"


@pytest.mark.asyncio
async def test_incomplete_month_marks_the_year_incomplete(integration_db_session):
    """GIVEN a year whose last month is not complete
    WHEN the factors are computed
    THEN that month and the annual row are incomplete, the others complete."""
    session = integration_db_session
    station = await _station_with_dju(session, mois_complets=11)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.mairie,
        station_meteo_id=station.numero_poste,
    )
    await _consumption(session, site)

    await compute_site_factors(session, site.id)
    await session.commit()

    rows = await _rows(session, site.id)
    assert [r.est_complet for r in rows if r.mois in (11, 12, None)] == [
        True,
        False,
        False,
    ]


@pytest.mark.asyncio
async def test_unmapped_usage_or_missing_station_gives_no_row(integration_db_session):
    """GIVEN a site without a station, then one with an usage without category
    WHEN the factors are computed
    THEN no row is written and the index says why."""
    session = integration_db_session
    sans_station = await SiteFactory.create(
        session=session, usage_principal=UsageBatimentEnum.ecole
    )
    station = await _station_with_dju(session)
    cimetiere = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.cimetiere,
        station_meteo_id=station.numero_poste,
    )

    assert await compute_site_factors(session, sans_station.id) == 0
    assert await compute_site_factors(session, cimetiere.id) == 0
    await session.commit()

    assert (await facteurs_du_site(session, sans_station.id)).motif_absence == (
        AjustementAbsenceEnum.site_sans_station
    )
    assert (await facteurs_du_site(session, cimetiere.id)).motif_absence == (
        AjustementAbsenceEnum.usage_sans_categorie
    )


@pytest.mark.asyncio
async def test_missing_usage_is_told_apart_from_an_unmapped_one(
    integration_db_session,
):
    """GIVEN a located site with a station but no usage, and one whose usage
    maps to no Operat category
    WHEN their factors are read
    THEN the first is asked for its usage and the second is told the
    adjustment does not apply."""
    session = integration_db_session
    station = await _station_with_dju(session)
    sans_usage = await SiteFactory.create(
        session=session, usage_principal=None, station_meteo_id=station.numero_poste
    )
    cimetiere = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.cimetiere,
        station_meteo_id=station.numero_poste,
    )
    await session.commit()

    assert (await facteurs_du_site(session, sans_usage.id)).motif_absence == (
        AjustementAbsenceEnum.usage_non_renseigne
    )
    assert (await facteurs_du_site(session, cimetiere.id)).motif_absence == (
        AjustementAbsenceEnum.usage_sans_categorie
    )


@pytest.mark.asyncio
async def test_unlocated_site_is_told_to_locate_itself(integration_db_session):
    """GIVEN a site with neither emprise nor positioned main address, and a
    located site without station
    WHEN their factors are read
    THEN the first one is reported as not located, the second as without station."""
    session = integration_db_session
    non_localise = await SiteFactory.create(
        session=session, adresse_principale=None, emprise=None
    )
    sans_station = await SiteFactory.create(session=session)
    await session.commit()

    assert (await facteurs_du_site(session, non_localise.id)).motif_absence == (
        AjustementAbsenceEnum.site_non_localise
    )
    assert (await facteurs_du_site(session, sans_station.id)).motif_absence == (
        AjustementAbsenceEnum.site_sans_station
    )


@pytest.mark.asyncio
async def test_recompute_replaces_the_previous_rows(integration_db_session):
    """GIVEN factors already computed for a site
    WHEN the site loses its station and is recomputed
    THEN the computed rows are gone."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await _consumption(session, site)
    await compute_site_factors(session, site.id)
    await session.commit()
    assert len(await _rows(session, site.id)) == 13

    site.station_meteo_id = None
    await compute_site_factors(session, site.id)
    await session.commit()

    assert await _rows(session, site.id) == []


@pytest.mark.asyncio
async def test_pdl_shared_by_two_sites_gets_the_weighted_factor(integration_db_session):
    """GIVEN a PDL distributed 75 / 25 between a school and an office site
    WHEN its factors are read
    THEN each period's factor is the share-weighted mean of the two sites'."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    bureaux = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.administratif,
        station_meteo_id=station.numero_poste,
    )
    pdl = await PDLElectriciteFactory.create(session=session, op=op)
    await DistributionPDLSitesFactory.create(
        session=session, pdl=pdl, site=ecole, percentage=75
    )
    await DistributionPDLSitesFactory.create(
        session=session, pdl=pdl, site=bureaux, percentage=25
    )
    await ConsommationPDLFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=2024, mois=1
    )
    await compute_site_factors(session, ecole.id)
    await compute_site_factors(session, bureaux.id)
    await session.commit()

    index = await facteurs_du_pdl(session, pdl.id)

    f_ecole = (await facteurs_du_site(session, ecole.id)).facteur((2024, 1))
    f_bureaux = (await facteurs_du_site(session, bureaux.id)).facteur((2024, 1))
    assert f_ecole != f_bureaux
    assert index.facteur((2024, 1)) == pytest.approx(
        0.75 * f_ecole + 0.25 * f_bureaux, abs=1e-5
    )
    assert index.station.numero_poste == station.numero_poste
    bloc = index.ajustement((2024, 1))
    assert (bloc.dju_chauffage_reel, bloc.dju_chauffage_normale) == (
        REEL_DJCH,
        NORMALE_DJCH,
    )


async def _shared_pdl(session, op, sites_and_shares):
    """One PDL distributed on the given ``(site, percentage)`` with a 2024
    January consumption."""
    pdl = await PDLElectriciteFactory.create(session=session, op=op)
    for site, percentage in sites_and_shares:
        await DistributionPDLSitesFactory.create(
            session=session, pdl=pdl, site=site, percentage=percentage
        )
    await ConsommationPDLFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=2024, mois=1
    )
    return pdl


@pytest.mark.asyncio
async def test_a_site_without_adjustment_weighs_one_in_the_pdl_factor(
    integration_db_session,
):
    """GIVEN a PDL split 50 / 50 between a school and a cemetery (no Operat
    category), plus an unlocated site at 0 %
    WHEN its factors are read
    THEN the factor is the mean of the school's and 1, the school's station is
    shown, and the 0 % site is ignored."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    cimetiere = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.cimetiere,
        station_meteo_id=station.numero_poste,
    )
    non_localise = await SiteFactory.create(
        session=session, op=op, adresse_principale=None, emprise=None
    )
    pdl = await _shared_pdl(
        session, op, [(ecole, 50), (cimetiere, 50), (non_localise, 0)]
    )
    await compute_site_factors(session, ecole.id)
    await compute_site_factors(session, cimetiere.id)
    await session.commit()

    index = await facteurs_du_pdl(session, pdl.id)

    f_ecole = (await facteurs_du_site(session, ecole.id)).facteur((2024, 1))
    assert f_ecole != 1
    assert index.facteur((2024, 1)) == pytest.approx((f_ecole + 1) / 2, abs=1e-5)
    assert index.station.numero_poste == station.numero_poste
    assert index.motif_absence is None


@pytest.mark.asyncio
async def test_a_shared_pdl_is_approximate_when_one_of_its_sites_is(
    integration_db_session,
):
    """GIVEN a PDL split between a site with declared surfaces and a site whose
    building has no floor area
    WHEN its factors are read
    THEN the block is flagged approximate, as the shares of one site are."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    exact = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(
        session=session, site=exact, surface_plancher=1000.0, surface_chauffee=800.0
    )
    estime = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.administratif,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(
        session=session, site=estime, surface_plancher=None, est_chauffe_refroidi=True
    )
    pdl = await _shared_pdl(session, op, [(exact, 60), (estime, 40)])
    await compute_site_factors(session, exact.id)
    await compute_site_factors(session, estime.id)
    await session.commit()

    assert (await facteurs_du_site(session, exact.id)).est_approximatif is False
    index = await facteurs_du_pdl(session, pdl.id)
    assert index.est_approximatif is True
    assert index.ajustement((2024, 1)).est_approximatif is True


@pytest.mark.asyncio
async def test_a_site_with_an_unknown_factor_blocks_the_pdl(integration_db_session):
    """GIVEN a PDL split between a school with factors and an unlocated site
    at 25 %, and another PDL shared by two cemeteries only
    WHEN their factors are read
    THEN the first says the site is not located and lists it with its share
    and an adjusted share of 0, the second that the usage has no category:
    nothing is adjusted."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    non_localise = await SiteFactory.create(
        session=session, op=op, nom="Annexe", adresse_principale=None, emprise=None
    )
    cimetieres = [
        await SiteFactory.create(
            session=session, op=op, usage_principal=UsageBatimentEnum.cimetiere
        )
        for _ in range(2)
    ]
    bloque = await _shared_pdl(session, op, [(ecole, 75), (non_localise, 25)])
    neutre = await _shared_pdl(session, op, [(s, 50) for s in cimetieres])
    await compute_site_factors(session, ecole.id)
    await session.commit()

    index_bloque = await facteurs_du_pdl(session, bloque.id)
    index_neutre = await facteurs_du_pdl(session, neutre.id)

    assert index_bloque.motif_absence == AjustementAbsenceEnum.site_non_localise
    assert index_bloque.facteur((2024, 1)) is None
    assert index_bloque.part_ajustee == 0.0
    [bloquant] = index_bloque.sites_non_ajustes
    assert (bloquant.site_id, bloquant.nom, bloquant.taux, bloquant.motif_absence) == (
        non_localise.id,
        "Annexe",
        0.25,
        AjustementAbsenceEnum.site_non_localise,
    )
    assert index_neutre.motif_absence == AjustementAbsenceEnum.usage_sans_categorie


@pytest.mark.asyncio
async def test_only_the_years_with_a_consumption_get_rows(integration_db_session):
    """GIVEN a station with degree-days for 2023 and 2024 and a school whose
    only consumption is in 2024
    WHEN the factors are computed
    THEN only 2024 gets its thirteen rows; without any consumption, none."""
    session = integration_db_session
    station = await _station_with_dju(session, annee=2024)
    for mois in range(1, 13):
        await DjuMensuelFactory.create(
            session=session, station=station, annee=2023, mois=mois, djch=150.0
        )
    sans_conso = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await _consumption(session, site, annee=2024)

    assert await compute_site_factors(session, sans_conso.id) == 0
    assert await compute_site_factors(session, site.id) == 13
    await session.commit()

    assert {r.annee for r in await _rows(session, site.id)} == {2024}


@pytest.mark.asyncio
async def test_a_year_with_a_delivery_alone_gets_its_rows(integration_db_session):
    """GIVEN a school heated with fuel oil only, with a single 2024 delivery
    WHEN the factors are computed
    THEN 2024 gets its thirteen rows: deliveries are adjusted too."""
    session = integration_db_session
    station = await _station_with_dju(session, annee=2024)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await _delivery(session, site, date(2024, 3, 10))

    assert await compute_site_factors(session, site.id) == 13
    await session.commit()

    assert {r.annee for r in await _rows(session, site.id)} == {2024}


@pytest.mark.asyncio
async def test_site_without_heated_surface_gets_no_row_and_says_why(
    integration_db_session,
):
    """GIVEN a school whose only building has a floor area but is declared
    neither heated nor cooled, with a consumption
    WHEN the factors are computed
    THEN no row is written (the factor would be 1 everywhere) and the index
    says the site has no heated surface."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(
        session=session, site=site, surface_plancher=1000.0, est_chauffe_refroidi=False
    )
    await _consumption(session, site)

    assert await compute_site_factors(session, site.id) == 0
    await session.commit()

    assert (await facteurs_du_site(session, site.id)).motif_absence == (
        AjustementAbsenceEnum.site_sans_surface_chauffee
    )


@pytest.mark.asyncio
async def test_all_buildings_declared_unheated_exclude_the_site_without_floor_area(
    integration_db_session,
):
    """GIVEN a school whose buildings are all declared unheated, none with a
    floor area, with a consumption
    WHEN the factors are computed
    THEN no row is written (the whole site is not taken as heated) and the
    index says the site has no heated surface."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    for _ in range(2):
        await BatimentFactory.create(
            session=session,
            site=site,
            surface_plancher=None,
            est_chauffe_refroidi=False,
        )
    await _consumption(session, site)

    assert await compute_site_factors(session, site.id) == 0
    await session.commit()

    assert (await facteurs_du_site(session, site.id)).motif_absence == (
        AjustementAbsenceEnum.site_sans_surface_chauffee
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, True], ids=["non précisé", "oui"])
async def test_a_flag_without_heated_surface_counts_the_floor_area_as_approximate(
    integration_db_session, flag
):
    """GIVEN a school whose only building has a floor area and a heated flag
    at yes or unknown, no heated surface, with a consumption
    WHEN the factors are computed and read
    THEN rows are written over the whole floor area and the blocks are
    flagged approximate."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(
        session=session, site=site, surface_plancher=1000.0, est_chauffe_refroidi=flag
    )
    await _consumption(session, site)

    assert await compute_site_factors(session, site.id) > 0
    await session.commit()

    index = await facteurs_du_site(session, site.id)
    assert index.motif_absence is None
    assert index.est_approximatif is True
    assert (await _rows(session, site.id))[0].part_surface_chauffee == 1.0
    assert index.ajustement((2024, 1)).est_approximatif is True


@pytest.mark.asyncio
async def test_imported_operat_factor_coexists_with_the_computed_one_and_wins(
    integration_db_session,
):
    """GIVEN a site holding an imported Operat factor for 2024
    WHEN its factors are computed
    THEN the computed rows are written beside the imported one, which the
    readers return for that period."""
    session = integration_db_session
    station = await _station_with_dju(session)
    site = await SiteFactory.create(
        session=session,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await BatimentFactory.create(session=session, site=site, surface_plancher=1000.0)
    await _consumption(session, site)
    session.add(
        AjustementClimatique(
            site_id=site.id,
            station_meteo_id=station.numero_poste,
            annee=2024,
            mois=None,
            facteur=1.5,
            methode=AjustementMethodeEnum.operat_import.value,
            est_complet=True,
            calcule_at=datetime.now(UTC),
        )
    )
    await session.flush()

    count = await compute_site_factors(session, site.id)
    await session.commit()

    rows = await _rows(session, site.id)
    assert count == 13 and len(rows) == 14
    assert sorted(row.methode for row in rows if row.mois is None) == [
        AjustementMethodeEnum.calcul_dju.value,
        AjustementMethodeEnum.operat_import.value,
    ]
    annuel = (await facteurs_du_site(session, site.id)).rows[(2024, None)]
    assert annuel.methode == AjustementMethodeEnum.operat_import.value
    assert annuel.facteur == pytest.approx(1.5)


@pytest.mark.asyncio
async def test_dju_constraint_names_are_the_ones_the_models_declare(
    integration_db_session,
):
    """GIVEN the schema built by the migrations
    WHEN the constraints of the DJU tables are listed
    THEN they carry the names of the models, without a doubled prefix."""
    names = set(
        (
            await integration_db_session.execute(
                text(
                    "SELECT conname FROM pg_constraint WHERE conrelid IN "
                    "('consommation_pdl'::regclass, 'ajustement_climatique'::regclass)"
                )
            )
        ).scalars()
    )
    assert {
        "ck_consommation_pdl_periodicite_valide",
        "ck_consommation_pdl_periodicite_annuelle_sur_janvier",
        "uq_ajustement_climatique_site_id_annee_mois_methode",
    } <= names
    assert not [name for name in names if name.startswith("ck_consommation_pdl_ck_")]


# --- pending refresh (IS-2260) and adjusted share (IS-2261) ---------------


@pytest.mark.asyncio
async def test_only_waiting_or_running_jobs_count_as_a_pending_refresh(
    integration_db_session,
):
    """GIVEN four sites with a job todo, doing, failed and succeeded, and a
    fifth without any
    WHEN the pending refreshes are looked up in one query
    THEN only the todo and doing ones are reported."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    sites = {
        status: await SiteFactory.create(session=session, op=op)
        for status in ("todo", "doing", "failed", "succeeded")
    }
    sans_job = await SiteFactory.create(session=session, op=op)
    await _job_row(session, sites["todo"].id, "todo", relocate=False)
    await _job_row(session, sites["doing"].id, "doing")
    await _job_row(session, sites["failed"].id, "failed")
    await _job_row(session, sites["succeeded"].id, "succeeded")
    await session.commit()

    pending = await sites_en_recalcul(
        session, [site.id for site in sites.values()] + [sans_job.id]
    )

    assert pending == {sites["todo"].id, sites["doing"].id}


@pytest.mark.asyncio
async def test_a_pending_refresh_replaces_the_stale_reason_of_a_site(
    integration_db_session,
):
    """GIVEN a site without station whose refresh job is waiting
    WHEN its factors are read
    THEN the block says recalcul_en_cours instead of site_sans_station, and
    says nothing of the kind once the job has succeeded."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    site = await SiteFactory.create(
        session=session, op=op, usage_principal=UsageBatimentEnum.ecole
    )
    await _job_row(session, site.id, "todo")
    await session.commit()

    pendant = (await facteurs_du_site(session, site.id)).ajustement((2024, 1))
    await session.execute(text("UPDATE procrastinate_jobs SET status = 'succeeded'"))
    await session.commit()
    apres = (await facteurs_du_site(session, site.id)).ajustement((2024, 1))

    assert (pendant.motif_absence, pendant.recalcul_en_cours) == (
        AjustementAbsenceEnum.recalcul_en_cours,
        True,
    )
    assert (apres.motif_absence, apres.recalcul_en_cours) == (
        AjustementAbsenceEnum.site_sans_station,
        False,
    )


@pytest.mark.asyncio
async def test_a_shared_pdl_is_in_recompute_when_one_of_its_sites_is(
    integration_db_session,
):
    """GIVEN a PDL split between two adjusted sites, one with a running job
    WHEN its factors are read
    THEN the weighted factor is still served and the block warns."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    sites = [
        await SiteFactory.create(
            session=session,
            op=op,
            usage_principal=usage,
            station_meteo_id=station.numero_poste,
        )
        for usage in (UsageBatimentEnum.ecole, UsageBatimentEnum.administratif)
    ]
    pdl = await _shared_pdl(session, op, [(sites[0], 60), (sites[1], 40)])
    for site in sites:
        await compute_site_factors(session, site.id)
    await _job_row(session, sites[1].id, "doing")
    await session.commit()

    bloc = (await facteurs_du_pdl(session, pdl.id)).ajustement((2024, 1))

    assert bloc.facteur is not None
    assert bloc.motif_absence is None
    assert bloc.recalcul_en_cours is True
    assert bloc.part_ajustee == 1.0
    assert bloc.sites_non_ajustes == []


@pytest.mark.asyncio
async def test_a_shared_pdl_tells_which_share_is_not_adjusted(integration_db_session):
    """GIVEN a PDL split 60 / 40 between a school and a place of worship
    WHEN its factors are read
    THEN the adjusted share is 0.6 and the place of worship is listed with
    its share and its reason, while the school's own view says nothing."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    eglise = await SiteFactory.create(
        session=session,
        op=op,
        nom="Église Saint-Martin",
        usage_principal=UsageBatimentEnum.cultuel,
        station_meteo_id=station.numero_poste,
    )
    pdl = await _shared_pdl(session, op, [(ecole, 60), (eglise, 40)])
    await compute_site_factors(session, ecole.id)
    await session.commit()

    bloc = (await facteurs_du_pdl(session, pdl.id)).ajustement((2024, 1))
    vue_site = (await facteurs_du_site(session, ecole.id)).ajustement((2024, 1))

    assert bloc.facteur is not None
    assert bloc.part_ajustee == 0.6
    [non_ajuste] = bloc.sites_non_ajustes
    assert (non_ajuste.site_id, non_ajuste.nom, non_ajuste.taux) == (
        eglise.id,
        "Église Saint-Martin",
        0.4,
    )
    assert non_ajuste.motif_absence == AjustementAbsenceEnum.usage_sans_categorie
    assert (vue_site.part_ajustee, vue_site.sites_non_ajustes) == (None, None)


@pytest.mark.asyncio
async def test_a_single_site_pdl_is_fully_adjusted(integration_db_session):
    """GIVEN a PDL attached to one school
    WHEN its factors are read
    THEN the adjusted share is 1 with no site listed."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    pdl = await _shared_pdl(session, op, [(ecole, 100)])
    await compute_site_factors(session, ecole.id)
    await session.commit()

    bloc = (await facteurs_du_pdl(session, pdl.id)).ajustement((2024, 1))

    assert bloc.facteur is not None
    assert (bloc.part_ajustee, bloc.sites_non_ajustes) == (1.0, [])


@pytest.mark.asyncio
async def test_a_single_site_pdl_that_is_not_adjusted_says_so(
    integration_db_session,
):
    """GIVEN a PDL attached to one place of worship
    WHEN its factors are read
    THEN there is no factor, an adjusted share of 0 and the site listed alone
    with a share of 1, as it would be in a shared PDL."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    eglise = await SiteFactory.create(
        session=session,
        op=op,
        nom="Église Saint-Martin",
        usage_principal=UsageBatimentEnum.cultuel,
        station_meteo_id=station.numero_poste,
    )
    pdl = await _shared_pdl(session, op, [(eglise, 100)])
    await session.commit()

    bloc = (await facteurs_du_pdl(session, pdl.id)).ajustement((2024, 1))

    assert bloc.facteur is None
    assert bloc.motif_absence == AjustementAbsenceEnum.usage_sans_categorie
    assert bloc.part_ajustee == 0.0
    [seul] = bloc.sites_non_ajustes
    assert (seul.site_id, seul.nom, seul.taux, seul.motif_absence) == (
        eglise.id,
        "Église Saint-Martin",
        1.0,
        AjustementAbsenceEnum.usage_sans_categorie,
    )


@pytest.mark.asyncio
async def test_a_pdl_whose_sites_all_weigh_one_has_no_adjusted_share(
    integration_db_session,
):
    """GIVEN a PDL split between two places of worship
    WHEN its factors are read
    THEN there is no factor, the reason of the main site, an adjusted share
    of 0 and both sites listed."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    sites = [
        await SiteFactory.create(
            session=session,
            op=op,
            usage_principal=UsageBatimentEnum.cultuel,
            station_meteo_id=station.numero_poste,
        )
        for _ in range(2)
    ]
    pdl = await _shared_pdl(session, op, [(sites[0], 70), (sites[1], 30)])
    await session.commit()

    bloc = (await facteurs_du_pdl(session, pdl.id)).ajustement((2024, 1))

    assert bloc.facteur is None
    assert bloc.motif_absence == AjustementAbsenceEnum.usage_sans_categorie
    assert bloc.part_ajustee == 0.0
    assert [s.taux for s in bloc.sites_non_ajustes] == [0.7, 0.3]


@pytest.mark.asyncio
async def test_compute_site_factors_caches_the_site_reason(integration_db_session):
    """GIVEN an unlocated site, a place of worship with a station and a school
    with a station and degree-days
    WHEN their factors are computed, then the school's usage is changed and
    recomputed
    THEN site.motif_ajustement holds each site's reason (null for the adjusted
    school) and follows the next recompute."""
    session = integration_db_session
    station = await _station_with_dju(session)
    op = await OrganismePublicFactory.create(session=session)
    non_localise = await SiteFactory.create(
        session=session, op=op, adresse_principale=None, emprise=None
    )
    eglise = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.cultuel,
        station_meteo_id=station.numero_poste,
    )
    ecole = await SiteFactory.create(
        session=session,
        op=op,
        usage_principal=UsageBatimentEnum.ecole,
        station_meteo_id=station.numero_poste,
    )
    await _consumption(session, ecole)
    await session.commit()

    for site in (non_localise, eglise, ecole):
        await compute_site_factors(session, site.id)
    await session.commit()
    avant = {
        site.id: (await session.get(Site, site.id)).motif_ajustement
        for site in (non_localise, eglise, ecole)
    }
    ecole.usage_principal = UsageBatimentEnum.cultuel
    await session.commit()
    await compute_site_factors(session, ecole.id)
    await session.commit()
    await session.refresh(ecole)

    assert avant == {
        non_localise.id: AjustementAbsenceEnum.site_non_localise.value,
        eglise.id: AjustementAbsenceEnum.usage_sans_categorie.value,
        ecole.id: None,
    }
    assert ecole.motif_ajustement == AjustementAbsenceEnum.usage_sans_categorie.value
