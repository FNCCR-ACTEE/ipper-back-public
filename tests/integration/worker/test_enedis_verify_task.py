"""Integration tests for the ``verify_enedis_pdl`` Procrastinate task.

Runs the real task body against a real ``AsyncSession``: the PDL is loaded
by the task itself, so the joined-table subclass columns (``est_communicant`` on
``pdl_electricite``) must be loaded eagerly — under an ``AsyncSession`` a
lazy load raises ``MissingGreenlet``. Only the SGE call is mocked.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pdl import PDLElectricite
from app.schemas.pdl_distributor import PDLVerifyDistributorResponse
from app.schemas.pdl_enedis import PDLEnedisDataResponse
from app.worker.tasks.enedis_verify import verify_enedis_pdl

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory


_SESSION_FACTORY_PATH = "app.worker.tasks.enedis_verify.require_session_factory"


def _session_factory(session: AsyncSession):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _dtc(*, est_communicant: bool | None, consent_given: bool):
    return PDLVerifyDistributorResponse(
        exists=True,
        consent_given=consent_given,
        code="SGT200",
        libelle="Succès",
        data=PDLEnedisDataResponse(est_communicant=est_communicant),
    )


async def _run_task(session: AsyncSession, pdl_id, dtc, *, pending=True):
    defer = AsyncMock(return_value=True)
    with (
        patch(_SESSION_FACTORY_PATH, return_value=_session_factory(session)),
        patch("app.services.pdl_enedis.fetch_enedis_data", AsyncMock(return_value=dtc)),
        patch(
            "app.services.enedis_sync.is_backfill_pending",
            AsyncMock(return_value=pending),
        ),
        patch("app.services.enedis_sync.defer_pdl_backfill", defer),
    ):
        result = await verify_enedis_pdl(pdl_id=str(pdl_id))
    return result, defer


async def _reload(session: AsyncSession, pdl_id) -> PDLElectricite:
    session.expunge_all()
    return (
        await session.execute(select(PDLElectricite).where(PDLElectricite.id == pdl_id))
    ).scalar_one()


@pytest.mark.asyncio
async def test_point_found_without_meter_block_keeps_declared_communicant(
    integration_db_session: AsyncSession,
):
    """GIVEN a PRM electricity PDL declared non-communicating
    WHEN the task verifies it and SGE answers without the meter block
    (no consent) THEN the PDL is stamped as connected to Enedis, the
    declarative ``est_communicant`` is kept and the pending backfill is still
    deferred (the flag does not gate the sync)."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    pdl = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, est_communicant=False, distributeur=None
    )
    # The task must load the subclass columns itself.
    integration_db_session.expunge_all()

    result, defer = await _run_task(
        integration_db_session, pdl.id, _dtc(est_communicant=None, consent_given=False)
    )

    assert result["status"] == "verified"
    assert result["est_communicant"] is None
    assert result["backfill_deferred"] is True
    defer.assert_awaited_once_with(pdl.id, str(op.id))

    stored = await _reload(integration_db_session, pdl.id)
    assert stored.distributeur == "enedis"
    assert stored.distributeur_verifie_at is not None
    assert stored.est_communicant is False


@pytest.mark.asyncio
async def test_point_found_with_meter_block_overwrites_communicant_and_defers(
    integration_db_session: AsyncSession,
):
    """GIVEN a PRM electricity PDL declared non-communicating
    WHEN SGE answers with a communicating meter block (consent)
    THEN ``est_communicant`` is overwritten and the pending backfill is deferred."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    pdl = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, est_communicant=False, distributeur=None
    )
    integration_db_session.expunge_all()

    result, defer = await _run_task(
        integration_db_session, pdl.id, _dtc(est_communicant=True, consent_given=True)
    )

    assert result["status"] == "verified"
    assert result["est_communicant"] is True
    assert result["backfill_deferred"] is True
    defer.assert_awaited_once_with(pdl.id, str(op.id))

    stored = await _reload(integration_db_session, pdl.id)
    assert stored.distributeur == "enedis"
    assert stored.est_communicant is True
