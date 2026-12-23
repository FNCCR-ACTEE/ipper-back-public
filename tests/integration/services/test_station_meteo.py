"""Integration tests for the weather station assignment of a site."""

import pytest

from app.services.station_meteo import assign_station, site_code_insee, site_point

from tests.factory.adresse import AdresseFactory
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.station_meteo import (
    StationMeteoDepartementFactory,
    StationMeteoFactory,
)


async def _paris_stations(session):
    """Two stations serving Paris: a littoral one first, the reference second."""
    littoral = await StationMeteoFactory.create(
        session=session, com_part="Littoral", altitude_m=5
    )
    reference = await StationMeteoFactory.create(session=session, altitude_m=75)
    for station in (littoral, reference):
        await StationMeteoDepartementFactory.create(
            session=session, station=station, departement="75"
        )
    return littoral, reference


@pytest.mark.asyncio
async def test_site_with_an_address_gets_the_station_of_its_departement(
    integration_db_session,
):
    """GIVEN a Paris site (inland commune) and two stations for the 75
    WHEN a station is assigned without altitude
    THEN the only non-littoral station is stored with the assignment date."""
    session = integration_db_session
    _, reference = await _paris_stations(session)
    site = await SiteFactory.create(session=session)

    station = await assign_station(session, site, altitude=None, located=True)
    await session.commit()

    assert station is reference
    assert site.station_meteo_id == reference.numero_poste
    assert site.altitude_m is None
    assert site.station_affectee_at is not None


@pytest.mark.asyncio
async def test_altitude_is_rounded_and_stored(integration_db_session):
    """GIVEN a Paris site and an IGN altitude
    WHEN a station is assigned
    THEN the altitude is stored as an integer."""
    session = integration_db_session
    await _paris_stations(session)
    site = await SiteFactory.create(session=session)

    await assign_station(session, site, altitude=57.6, located=True)

    assert site.altitude_m == 58


@pytest.mark.asyncio
async def test_commune_comes_from_the_parcelle_when_there_is_no_address(
    integration_db_session,
):
    """GIVEN a site without address but with a cadastral parcelle
    WHEN its commune is resolved
    THEN the INSEE prefix of the parcelle reference applies."""
    session = integration_db_session
    site = await SiteFactory.create(session=session, adresse_principale=None)
    await SiteParcelleFactory.create(
        session=session, site=site, reference_cadastrale="940800000O0247"
    )

    assert await site_code_insee(session, site) == "94080"


@pytest.mark.asyncio
async def test_arrondissement_codes_resolve_to_the_commune(integration_db_session):
    """GIVEN a site addressed in the 8th arrondissement of Marseille, then one
    located by a parcelle of the same arrondissement
    WHEN their commune is resolved
    THEN the commune code of Marseille applies, the one of the loi littoral list."""
    session = integration_db_session
    adresse = await AdresseFactory.create(session=session, code_insee="13208")
    par_adresse = await SiteFactory.create(session=session, adresse_principale=adresse)
    par_parcelle = await SiteFactory.create(session=session, adresse_principale=None)
    await SiteParcelleFactory.create(
        session=session, site=par_parcelle, reference_cadastrale="132080000A0001"
    )

    assert await site_code_insee(session, par_adresse) == "13055"
    assert await site_code_insee(session, par_parcelle) == "13055"


@pytest.mark.asyncio
async def test_site_without_representative_point_gets_no_station(
    integration_db_session,
):
    """GIVEN a site with a parcelle naming a single-station département but
    neither emprise nor positioned address
    WHEN a station is assigned
    THEN none is stored, the user has to locate the site first."""
    session = integration_db_session
    only = await StationMeteoFactory.create(session=session)
    await StationMeteoDepartementFactory.create(
        session=session, station=only, departement="94"
    )
    site = await SiteFactory.create(
        session=session, adresse_principale=None, emprise=None
    )
    await SiteParcelleFactory.create(
        session=session, site=site, reference_cadastrale="940800000O0247"
    )

    assert await assign_station(session, site, altitude=None, located=False) is None
    assert site.station_meteo_id is None
    assert site.station_affectee_at is not None


@pytest.mark.asyncio
async def test_site_without_commune_gets_no_station(integration_db_session):
    """GIVEN a site without address nor parcelle
    WHEN a station is assigned
    THEN none is stored but the assignment date is."""
    session = integration_db_session
    site = await SiteFactory.create(session=session, adresse_principale=None)

    assert await assign_station(session, site, altitude=10.0, located=True) is None
    assert site.station_meteo_id is None
    assert site.station_affectee_at is not None


@pytest.mark.asyncio
async def test_representative_point_falls_back_to_the_address(integration_db_session):
    """GIVEN a site without emprise but with an address
    WHEN its representative point is read
    THEN the address position applies."""
    session = integration_db_session
    adresse = await AdresseFactory.create(session=session)
    site = await SiteFactory.create(
        session=session, adresse_principale=adresse, emprise=None
    )

    assert await site_point(session, site.id) == pytest.approx((2.4255611, 48.8481729))
