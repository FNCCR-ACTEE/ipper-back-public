"""Integration tests for the Enedis backfill sweep filtering query.

Runs ``backfill_all_consented_ops`` against the real database and the
in-memory Procrastinate connector: the pending-PDL join (consent gating +
``backfill_completed_at`` marker + Enedis-PDL predicate) and the
deferred jobs are checked end to end.
"""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.pdl_sync_state import PDLSyncState
from app.services.enedis_sync import backfill_all_consented_ops, compute_backfill_window

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLGazNaturelFactory


#: Fields making an electricity PDL eligible for the Enedis sync (V1 scope).
_ENEDIS = {"est_communicant": True, "distributeur": "enedis"}


async def _add_consent(
    session: AsyncSession, op_id: str, status: ConsentementCollecteStatutEnum
):
    await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op_id,
            provider=ConsentementProviderEnum.enedis.value,
            status=status.value,
        ),
    )


async def _add_sync_state(session: AsyncSession, pdl_id, *, backfill_completed_at):
    await async_insert_and_commit(
        session,
        PDLSyncState(
            pdl_id=pdl_id,
            provider=ConsentementProviderEnum.enedis.value,
            backfill_completed_at=backfill_completed_at,
        ),
    )


@pytest.mark.asyncio
async def test_sweep_defers_only_pending_pdls_under_active_consent(
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN PDLs in every gating situation (no sync state, unmarked state,
    completed backfill, gas PDL, non-communicating / unverified / non-PRM
    electricity PDLs, no/revoked consent)
    WHEN the sweep runs
    THEN only the never-backfilled Enedis PDLs under an active consent are
    deferred (the ``est_communicant`` flag does not gate the sweep), as backfill
    jobs with the dedicated lock."""
    op_a = await OrganismePublicFactory.create(session=integration_db_session)
    op_b = await OrganismePublicFactory.create(session=integration_db_session)
    op_c = await OrganismePublicFactory.create(session=integration_db_session)
    await _add_consent(
        integration_db_session, op_a.id, ConsentementCollecteStatutEnum.active
    )
    await _add_consent(
        integration_db_session, op_c.id, ConsentementCollecteStatutEnum.revoked
    )

    # OP A (active consent): p1 never synced, p2 synced but never backfilled,
    # p3 backfill already completed, p4 declared non-communicating but
    # connected to Enedis (swept: the flag does not gate the sync), plus a
    # gas PDL that must be ignored.
    p1 = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_a, **_ENEDIS
    )
    p2 = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_a, **_ENEDIS
    )
    p3 = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_a, **_ENEDIS
    )
    p4 = await PDLElectriciteFactory.create(
        session=integration_db_session,
        op=op_a,
        est_communicant=False,
        distributeur="enedis",
    )
    await PDLGazNaturelFactory.create(session=integration_db_session, op=op_a)
    # Out of scope: never verified against Enedis (distributeur NULL), or
    # not a 14-digit PRM.
    await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_a, est_communicant=True, distributeur=None
    )
    await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_a, pdl_identifier="LOCAL-1234", **_ENEDIS
    )
    await _add_sync_state(integration_db_session, p2.id, backfill_completed_at=None)
    await _add_sync_state(
        integration_db_session,
        p3.id,
        backfill_completed_at=datetime.now(UTC),
    )

    # OP B has no consent, OP C's consent is revoked: never swept.
    await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_b, **_ENEDIS
    )
    await PDLElectriciteFactory.create(
        session=integration_db_session, op=op_c, **_ENEDIS
    )

    result = await backfill_all_consented_ops(integration_db_session)

    assert result == {"total_ops": 1, "total_pdls": 3, "deferred": 3}

    jobs = list(procrastinate_in_memory.jobs.values())
    assert len(jobs) == 3
    date_debut, date_fin = compute_backfill_window(date.today())
    deferred_pdl_ids = set()
    for job in jobs:
        assert job["task_name"].endswith("sync_enedis_pdl")
        assert job["args"]["backfill"] is True
        assert job["args"]["date_debut"] == date_debut.isoformat()
        assert job["args"]["date_fin"] == date_fin.isoformat()
        assert job["queueing_lock"] == f"enedis-backfill-pdl-{job['args']['pdl_id']}"
        deferred_pdl_ids.add(job["args"]["pdl_id"])
    assert deferred_pdl_ids == {str(p1.id), str(p2.id), str(p4.id)}


@pytest.mark.asyncio
async def test_sweep_is_a_noop_once_all_pdls_are_backfilled(
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """GIVEN every consented PDL already carries the backfill marker
    WHEN the sweep runs
    THEN nothing is deferred (weekly runs converge to a no-op)."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    await _add_consent(
        integration_db_session, op.id, ConsentementCollecteStatutEnum.active
    )
    pdl = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, **_ENEDIS
    )
    await _add_sync_state(
        integration_db_session,
        pdl.id,
        backfill_completed_at=datetime.now(UTC),
    )

    result = await backfill_all_consented_ops(integration_db_session)

    assert result == {"total_ops": 0, "total_pdls": 0, "deferred": 0}
    assert len(procrastinate_in_memory.jobs) == 0
