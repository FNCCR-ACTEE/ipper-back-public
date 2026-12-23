"""Integration tests for the DJU refresh: bootstrap on an empty database,
monthly refresh from a simulated Météo-France, yearly reconciliation and
site factors, end to end on a real session."""

import calendar
from datetime import UTC, date, datetime
import gzip
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import func, select

from app.enums.usage_batiment import UsageBatimentEnum
from app.exceptions.dju import DjuMeteoFranceFilesError
from app.models import AjustementClimatique, DjuMensuel, Site, StationMeteo
from app.services import site_climat as site_climat_service
from app.services.dju_meteo_france import DATASET_URL
from app.services.dju_referentiel import load_workbooks
from app.services.dju_refresh import refresh_dju

from tests.factory.adresse import AdresseFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory


AMBERIEU = "01089001"
# IGN altitude of the sites: the Ain has two inland stations (Ambérieu at
# 251 m, Sutrieu at 878 m), the nearest in altitude wins.
AMBERIEU_ALTITUDE = 250.0
SUTRIEU = "01414001"
HEADER = "NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJ;RR;QRR;TN;QTN;TX;QTX;TM"
LATEST_URL = "https://files.test/Q_01_latest-2026-2027_RR-T-Vent.csv.gz"
AISNE_LATEST_URL = "https://files.test/Q_02_latest-2026-2027_RR-T-Vent.csv.gz"
SAINT_QUENTIN = "02320001"
PREVIOUS_URL = "https://files.test/Q_01_previous-1950-2025_RR-T-Vent.csv.gz"
TODAY = date(2026, 2, 15)


def _days(annee: int, mois: int, until: int | None = None):
    last = until or calendar.monthrange(annee, mois)[1]
    return [f"{annee}{mois:02d}{d:02d}" for d in range(1, last + 1)]


def _gz(days: list[str], tn="2.0", tx="10.0") -> bytes:
    lines = [HEADER] + [
        f"{AMBERIEU};AMBERIEU;45.9;5.3;250;{d};0.0;1;{tn};1;{tx};1;" for d in days
    ]
    return gzip.compress(("\n".join(lines) + "\n").encode())


def _meteo_france(*, aisne_unavailable: bool = False) -> httpx.MockTransport:
    """One département served: Ambérieu with a complete January 2026, ten
    days of February, and a full 2025 in the consolidated file. With
    ``aisne_unavailable`` the dataset also lists the Aisne file, which the
    server fails to serve."""
    latest = _gz(_days(2026, 1) + _days(2026, 2, until=10))
    previous = _gz(
        [d for m in range(1, 13) for d in _days(2025, m)], tn="5.0", tx="15.0"
    )
    urls = [LATEST_URL, PREVIOUS_URL] + (
        [AISNE_LATEST_URL] if aisne_unavailable else []
    )
    resources = {"resources": [{"url": url} for url in urls]}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == DATASET_URL:
            return httpx.Response(200, content=json.dumps(resources).encode())
        if url == LATEST_URL:
            return httpx.Response(200, content=latest)
        if url == PREVIOUS_URL:
            return httpx.Response(200, content=previous)
        if url == AISNE_LATEST_URL:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def _consumption(session, site, annee):
    """One PDL distributed on the site with one consumption in ``annee``."""
    op = await OrganismePublicFactory.create(session=session)
    pdl = await PDLElectriciteFactory.create(session=session, op=op)
    await DistributionPDLSitesFactory.create(session=session, pdl=pdl, site=site)
    await ConsommationPDLFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, annee=annee, mois=1
    )


async def _delivery(session, site, jour: date):
    """One off-network PDL distributed on the site with one delivery on ``jour``
    and no consumption row at all."""
    op = await OrganismePublicFactory.create(session=session)
    pdl = await PDLOffNetworkFactory.create(session=session, op=op)
    await DistributionPDLSitesFactory.create(session=session, pdl=pdl, site=site)
    await LivraisonFactory.create(
        session=session, pdl=pdl, pdl_id=pdl.id, date_livraison=jour
    )


async def _mensuel(session, annee, mois):
    return await session.scalar(
        select(DjuMensuel).where(
            DjuMensuel.station_meteo_id == AMBERIEU,
            DjuMensuel.annee == annee,
            DjuMensuel.mois == mois,
        )
    )


@pytest.mark.asyncio
async def test_first_run_bootstraps_refreshes_reconciles_and_computes(
    integration_db_session,
):
    """GIVEN an empty referential, a school in Ambérieu and a simulated Météo-France
    WHEN the refresh runs for the first time on 2026-02-15
    THEN the workbooks are loaded, the site gets its station, January 2026 is
    complete and February not, 2025 is reloaded from the consolidated file,
    the other stations are reported silent and the site has factors."""
    session = integration_db_session
    adresse = await AdresseFactory.create(
        session=session, code_insee="01089", nom_commune="Ambérieu"
    )
    site = await SiteFactory.create(
        session=session,
        adresse_principale=adresse,
        usage_principal=UsageBatimentEnum.ecole,
    )
    await _consumption(session, site, annee=2026)
    assert await session.scalar(select(func.count()).select_from(StationMeteo)) == 0

    with patch(
        "app.services.site_climat.station_meteo_service.fetch_altitudes",
        AsyncMock(side_effect=lambda points: [AMBERIEU_ALTITUDE] * len(points)),
    ):
        async with httpx.AsyncClient(transport=_meteo_france()) as client:
            result = await refresh_dju(session, client=client, today=TODAY)

    assert result["referentiel_workbooks_loaded"]["stations"] == 168
    assert result["sites_assigned"] == 1
    assert (await session.get(Site, site.id)).station_meteo_id == AMBERIEU

    janvier = await _mensuel(session, 2026, 1)
    fevrier = await _mensuel(session, 2026, 2)
    assert (janvier.est_complet, janvier.nombre_jours, janvier.source_fichier) == (
        True,
        31,
        "latest-2026-2027",
    )
    assert janvier.djch == pytest.approx(31 * 12.0)
    assert (fevrier.est_complet, fevrier.nombre_jours) == (False, 10)
    assert result["station_months_refreshed"] == 2

    # 2025 came from latest-2025-2026 in the workbook: reloaded from previous
    decembre_2025 = await _mensuel(session, 2025, 12)
    assert decembre_2025.source_fichier == "previous-1950-2025"
    assert decembre_2025.djch == pytest.approx(31 * 8.0)
    assert result["station_months_reconciled"] == 12

    assert AMBERIEU not in result["silent_stations"]
    assert SUTRIEU in result["silent_stations"]
    station = await session.get(StationMeteo, AMBERIEU)
    assert station.verifiee_at is not None

    assert result["factor_rows"] > 0
    annual_2026 = await session.scalar(
        select(AjustementClimatique).where(
            AjustementClimatique.site_id == site.id,
            AjustementClimatique.annee == 2026,
            AjustementClimatique.mois.is_(None),
        )
    )
    assert annual_2026.est_complet is False  # February is still open


@pytest.mark.asyncio
async def test_a_site_with_deliveries_only_gets_its_factors(integration_db_session):
    """GIVEN a site in Ambérieu whose only PDL is off-network, with one fuel
    delivery in January 2026 and no consumption row
    WHEN the monthly refresh runs
    THEN the site is recomputed like a site with consumptions and has its
    annual 2026 factor row."""
    session = integration_db_session
    adresse = await AdresseFactory.create(
        session=session, code_insee="01089", nom_commune="Ambérieu"
    )
    site = await SiteFactory.create(
        session=session,
        adresse_principale=adresse,
        usage_principal=UsageBatimentEnum.ecole,
    )
    await _delivery(session, site, date(2026, 1, 15))

    with patch(
        "app.services.site_climat.station_meteo_service.fetch_altitudes",
        AsyncMock(side_effect=lambda points: [AMBERIEU_ALTITUDE] * len(points)),
    ):
        async with httpx.AsyncClient(transport=_meteo_france()) as client:
            result = await refresh_dju(session, client=client, today=TODAY)

    assert (await session.get(Site, site.id)).station_meteo_id == AMBERIEU
    assert result["factor_rows"] > 0
    annual_2026 = await session.scalar(
        select(AjustementClimatique).where(
            AjustementClimatique.site_id == site.id,
            AjustementClimatique.annee == 2026,
            AjustementClimatique.mois.is_(None),
        )
    )
    assert annual_2026 is not None


@pytest.mark.asyncio
async def test_an_unreadable_file_does_not_lose_the_others(
    integration_db_session, monkeypatch
):
    """GIVEN a site in the Ain and a Météo-France serving the Ain file but
    failing the Aisne one at every attempt
    WHEN the refresh runs
    THEN the Ain months are stored and the factors computed, the Aisne
    station is not reported silent while Sutrieu (absent from its file) is,
    and the pass ends with the error naming the Aisne file."""
    session = integration_db_session
    monkeypatch.setattr("app.services.dju_meteo_france.RETRY_WAIT_SECONDS", 0)
    adresse = await AdresseFactory.create(
        session=session, code_insee="01089", nom_commune="Ambérieu"
    )
    site = await SiteFactory.create(
        session=session,
        adresse_principale=adresse,
        usage_principal=UsageBatimentEnum.ecole,
    )
    await _consumption(session, site, annee=2026)

    with patch(
        "app.services.site_climat.station_meteo_service.fetch_altitudes",
        AsyncMock(side_effect=lambda points: [AMBERIEU_ALTITUDE] * len(points)),
    ):
        async with httpx.AsyncClient(
            transport=_meteo_france(aisne_unavailable=True)
        ) as client:
            with pytest.raises(DjuMeteoFranceFilesError) as info:
                await refresh_dju(session, client=client, today=TODAY)

    result = info.value.result
    assert list(result["failed_files"]) == ["Q_02_latest-2026-2027"]
    assert "503" in result["failed_files"]["Q_02_latest-2026-2027"]
    assert "Q_02_latest-2026-2027" in str(info.value)
    assert result["station_months_refreshed"] == 2
    assert SAINT_QUENTIN not in result["silent_stations"]
    assert SUTRIEU in result["silent_stations"]
    assert result["factor_rows"] > 0
    # Committed despite the failure: visible from a new transaction
    await session.rollback()
    assert (await _mensuel(session, 2026, 1)) is not None
    assert (
        await session.scalar(
            select(func.count())
            .select_from(AjustementClimatique)
            .where(AjustementClimatique.site_id == site.id)
        )
    ) == result["factor_rows"]


@pytest.mark.asyncio
async def test_second_run_skips_the_bootstrap_and_the_reconciliation(
    integration_db_session,
):
    """GIVEN a referential already loaded and reconciled
    WHEN the refresh runs again
    THEN nothing is bootstrapped, 2025 is not reloaded, the months are
    refreshed again."""
    session = integration_db_session
    async with httpx.AsyncClient(transport=_meteo_france()) as client:
        first = await refresh_dju(session, client=client, today=TODAY)
        second = await refresh_dju(session, client=client, today=TODAY)

    assert (
        first["referentiel_workbooks_loaded"] is not None
        and first["station_months_reconciled"] == 12
    )
    assert second["referentiel_workbooks_loaded"] is None
    assert second["sites_assigned"] == 0
    assert second["station_months_reconciled"] == 0
    assert second["station_months_refreshed"] == 2


@pytest.mark.asyncio
async def test_interrupted_bootstrap_is_finished_by_the_next_run(
    integration_db_session,
):
    """GIVEN the workbooks loaded but no site assigned (a bootstrap interrupted
    by the IGN service) and a school in Ambérieu
    WHEN the refresh runs
    THEN nothing is bootstrapped again, the site gets its station and its factors."""
    session = integration_db_session
    await load_workbooks(session, datetime.now(UTC))
    await session.commit()
    adresse = await AdresseFactory.create(
        session=session, code_insee="01089", nom_commune="Ambérieu"
    )
    site = await SiteFactory.create(
        session=session,
        adresse_principale=adresse,
        usage_principal=UsageBatimentEnum.ecole,
    )
    await _consumption(session, site, annee=2026)
    assert site.station_affectee_at is None

    with patch(
        "app.services.site_climat.station_meteo_service.fetch_altitudes",
        AsyncMock(side_effect=lambda points: [AMBERIEU_ALTITUDE] * len(points)),
    ):
        async with httpx.AsyncClient(transport=_meteo_france()) as client:
            result = await refresh_dju(session, client=client, today=TODAY)

    assert result["referentiel_workbooks_loaded"] is None
    assert result["sites_assigned"] == 1
    assert (await session.get(Site, site.id)).station_meteo_id == AMBERIEU
    assert result["factor_rows"] > 0


@pytest.mark.asyncio
async def test_assignment_works_by_chunks_and_commits_each(
    integration_db_session, monkeypatch
):
    """GIVEN the workbooks loaded, three sites in Ambérieu and chunks of two
    WHEN the pending sites are assigned
    THEN the IGN service is called once per chunk and every site is dated."""
    session = integration_db_session
    await load_workbooks(session, datetime.now(UTC))
    await session.commit()
    adresse = await AdresseFactory.create(
        session=session, code_insee="01089", nom_commune="Ambérieu"
    )
    for _ in range(3):
        await SiteFactory.create(session=session, adresse_principale=adresse)
    monkeypatch.setattr(site_climat_service, "ASSIGN_CHUNK", 2)
    calls: list[int] = []

    async def _altitudes(points):
        calls.append(len(points))
        return [AMBERIEU_ALTITUDE] * len(points)

    with patch(
        "app.services.site_climat.station_meteo_service.fetch_altitudes",
        AsyncMock(side_effect=_altitudes),
    ):
        assigned = await site_climat_service.assign_all_stations(
            session, pending_only=True
        )
        again = await site_climat_service.assign_all_stations(
            session, pending_only=True
        )

    assert (assigned, again) == (3, 0)
    assert calls == [2, 1]
    dated = await session.scalar(
        select(func.count())
        .select_from(Site)
        .where(Site.station_affectee_at.is_not(None))
    )
    assert dated == 3


async def test_assignment_failure_does_not_stop_the_degree_day_refresh(
    integration_db_session,
):
    """GIVEN a loaded referential and an IGN outage during the station assignment
    WHEN the refresh runs
    THEN the error is reported in the result and the degree-days are refreshed
    anyway (the pending sites are retried by the next refresh)."""
    session = integration_db_session
    await load_workbooks(session, datetime.now(UTC))
    await session.commit()

    with patch(
        "app.services.dju_refresh.site_climat_service.assign_all_stations",
        AsyncMock(side_effect=RuntimeError("IGN down")),
    ):
        async with httpx.AsyncClient(transport=_meteo_france()) as client:
            result = await refresh_dju(session, client=client, today=TODAY)

    assert result["assignment_error"] == "IGN down"
    assert result["sites_assigned"] == 0
    assert result["station_months_refreshed"] == 2
    assert (await _mensuel(session, 2026, 1)).est_complet is True
