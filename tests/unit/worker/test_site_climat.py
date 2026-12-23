"""Unit tests for the per-site climatic refresh task."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.exceptions.site import SiteClimatSiteNotFoundError
from app.worker.tasks.site_climat import refresh_site_climat


_MODULE = "app.worker.tasks.site_climat"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _site(*, located: bool):
    site = MagicMock()
    site.id = uuid4()
    site.station_meteo_id = "01089001" if located else None
    site.station_affectee_at = datetime.now(UTC) if located else None
    return site


def _station():
    station = MagicMock()
    station.numero_poste = "01089001"
    return station


async def _run(site, *, relocate: bool):
    session = AsyncMock()
    session.get = AsyncMock(side_effect=[site, _station()])
    with (
        patch(
            f"{_MODULE}.require_session_factory", return_value=_session_factory(session)
        ),
        patch(
            f"{_MODULE}.station_meteo_service.refresh_site_station",
            AsyncMock(return_value=_station()),
        ) as relocation,
        patch(
            f"{_MODULE}.ajustement_service.compute_site_factors",
            AsyncMock(return_value=13),
        ) as factors,
    ):
        result = await refresh_site_climat(site_id=str(site.id), relocate=relocate)
    return result, relocation, factors, session


async def test_relocation_calls_the_ign_then_computes_the_factors():
    """GIVEN a located site
    WHEN the refresh runs with relocate
    THEN the station is reassigned (IGN) and the factors recomputed."""
    result, relocation, factors, session = await _run(
        _site(located=True), relocate=True
    )
    relocation.assert_awaited_once()
    factors.assert_awaited_once()
    session.commit.assert_awaited_once()
    assert result["relocated"] is True
    assert result["facteurs"] == 13


async def test_factors_only_refresh_keeps_the_station_of_a_located_site():
    """GIVEN a site already located
    WHEN the refresh runs without relocate (a consumption write)
    THEN the IGN is not called, the current station is reported and the
    factors are recomputed."""
    result, relocation, factors, _ = await _run(_site(located=True), relocate=False)
    relocation.assert_not_awaited()
    factors.assert_awaited_once()
    assert result == {
        "site_id": result["site_id"],
        "station": "01089001",
        "facteurs": 13,
        "relocated": False,
    }


async def test_factors_only_refresh_locates_a_site_never_evaluated():
    """GIVEN a site never located
    WHEN the refresh runs without relocate
    THEN it is located anyway, a first consumption deserves a station."""
    result, relocation, _, _ = await _run(_site(located=False), relocate=False)
    relocation.assert_awaited_once()
    assert result["relocated"] is True


async def test_missing_site_fails_so_the_job_is_retried():
    """GIVEN a job queued by a transaction that has not committed its site yet
    WHEN the job runs
    THEN it raises instead of succeeding with nothing done, and computes no factor."""
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    with (
        patch(
            f"{_MODULE}.require_session_factory", return_value=_session_factory(session)
        ),
        patch(
            f"{_MODULE}.ajustement_service.compute_site_factors", AsyncMock()
        ) as factors,
    ):
        with pytest.raises(SiteClimatSiteNotFoundError):
            await refresh_site_climat(site_id=str(uuid4()), relocate=True)
    factors.assert_not_awaited()
