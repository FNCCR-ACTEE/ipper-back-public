"""Unit tests for the Enedis consumption-retrieval Procrastinate task."""

from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.enums.pdl_class import PDLClassEnum
from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeConsentRefusedError,
    EnedisSgeTimeoutError,
)
from app.schemas.consommation_pdl_enedis import FetchConsommationsEnedisResponse
from app.worker.tasks.consommation_pdl_enedis import fetch_consommations_enedis


_SESSION_FACTORY_PATH = (
    "app.worker.tasks.consommation_pdl_enedis.require_session_factory"
)
_CORE_PATH = (
    "app.worker.tasks.consommation_pdl_enedis"
    ".consommation_pdl_enedis_service.fetch_and_upsert_consommations_enedis"
)


def _session_factory_returning(pdl):
    """Build a session-factory mock whose ``session.get`` resolves to ``pdl``."""
    session = AsyncMock()
    session.get.return_value = pdl

    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory(), session


def _summary() -> FetchConsommationsEnedisResponse:
    return FetchConsommationsEnedisResponse(
        mois_recuperes=2,
        mois_crees=1,
        mois_mis_a_jour=1,
        date_debut_effective=date(2025, 1, 1),
        date_fin_effective=date(2025, 2, 28),
        avertissements=[],
    )


class TestFetchConsommationsEnedisTask:
    async def test_noop_when_pdl_not_found(self):
        pdl_id = str(uuid.uuid4())
        factory, _ = _session_factory_returning(None)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=factory),
            patch(_CORE_PATH, new_callable=AsyncMock) as core,
        ):
            result = await fetch_consommations_enedis(pdl_id=pdl_id)

        assert result == {"pdl_id": pdl_id, "status": "pdl_not_found"}
        core.assert_not_awaited()

    async def test_noop_when_pdl_not_electricite(self):
        pdl_id = str(uuid.uuid4())
        pdl = SimpleNamespace(energy_class=PDLClassEnum.gaz_naturel)
        factory, _ = _session_factory_returning(pdl)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=factory),
            patch(_CORE_PATH, new_callable=AsyncMock) as core,
        ):
            result = await fetch_consommations_enedis(pdl_id=pdl_id)

        assert result == {"pdl_id": pdl_id, "status": "not_electricite"}
        core.assert_not_awaited()

    async def test_nominal_calls_core_with_parsed_dates(self):
        pdl_id = str(uuid.uuid4())
        pdl = SimpleNamespace(energy_class=PDLClassEnum.electricite)
        factory, session = _session_factory_returning(pdl)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=factory),
            patch(_CORE_PATH, new_callable=AsyncMock, return_value=_summary()) as core,
        ):
            result = await fetch_consommations_enedis(
                pdl_id=pdl_id, date_debut="2025-01-01", date_fin="2025-02-28"
            )

        core.assert_awaited_once_with(
            session,
            pdl,
            date_debut=date(2025, 1, 1),
            date_fin=date(2025, 2, 28),
        )
        assert result["pdl_id"] == pdl_id
        assert result["status"] == "ok"
        assert result["mois_recuperes"] == 2
        assert result["mois_crees"] == 1
        assert result["mois_mis_a_jour"] == 1

    async def test_none_dates_forwarded_as_none(self):
        pdl_id = str(uuid.uuid4())
        pdl = SimpleNamespace(energy_class=PDLClassEnum.electricite)
        factory, session = _session_factory_returning(pdl)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=factory),
            patch(_CORE_PATH, new_callable=AsyncMock, return_value=_summary()) as core,
        ):
            await fetch_consommations_enedis(pdl_id=pdl_id)

        core.assert_awaited_once_with(session, pdl, date_debut=None, date_fin=None)

    async def test_transient_error_propagates_for_retry(self):
        pdl_id = str(uuid.uuid4())
        pdl = SimpleNamespace(energy_class=PDLClassEnum.electricite)
        factory, _ = _session_factory_returning(pdl)

        with (
            patch(_SESSION_FACTORY_PATH, return_value=factory),
            patch(
                _CORE_PATH,
                new_callable=AsyncMock,
                side_effect=EnedisSgeTimeoutError(),
            ),
        ):
            with pytest.raises(EnedisSgeTimeoutError):
                await fetch_consommations_enedis(pdl_id=pdl_id)


class TestRetryPolicy:
    """Lock in the retry strategy: transient errors retried, functional not."""

    @staticmethod
    def _decision(exception: Exception, attempts: int = 0):
        job = MagicMock(attempts=attempts)
        return fetch_consommations_enedis.retry_strategy.get_retry_decision(
            exception=exception, job=job
        )

    def test_timeout_is_retried(self):
        assert self._decision(EnedisSgeTimeoutError()) is not None

    def test_api_error_is_retried(self):
        assert self._decision(EnedisSgeApiError("proxy unreachable")) is not None

    def test_functional_error_is_not_retried(self):
        assert self._decision(EnedisSgeConsentRefusedError("12345678901234")) is None

    def test_exhausted_attempts_not_retried(self):
        assert self._decision(EnedisSgeTimeoutError(), attempts=3) is None


class TestSyncDisabledKillSwitch:
    async def test_skips_when_sync_disabled(self):
        """GIVEN ENEDIS_SGE_SYNC_ENABLED=false
        WHEN a fetch job left in the queue runs
        THEN it returns without opening a session nor calling SGE."""
        pdl_id = str(uuid.uuid4())
        with (
            patch(
                "app.worker.tasks.consommation_pdl_enedis.get_enedis_sge_settings",
                return_value=SimpleNamespace(sync_enabled=False),
            ),
            patch(_SESSION_FACTORY_PATH) as session_factory,
            patch(_CORE_PATH, new_callable=AsyncMock) as core,
        ):
            result = await fetch_consommations_enedis(pdl_id=pdl_id)

        assert result == {"pdl_id": pdl_id, "status": "skipped_sync_disabled"}
        session_factory.assert_not_called()
        core.assert_not_awaited()
