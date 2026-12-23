"""Integration tests for the Enedis verification scope.

A verification is only repeated at Enedis consent creation: the sweeps only
pick PRM-shaped electricity PDLs never verified (``distributeur_verifie_at``
NULL) unless forced.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.enedis_sync import (
    count_prm_electricity_pdls,
    list_prm_electricity_pdl_ids,
)

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory


_VERIFIED = {"distributeur": "enedis", "distributeur_verifie_at": datetime.now(UTC)}


@pytest.mark.asyncio
async def test_sweep_selection_skips_verified_pdls_unless_forced(
    integration_db_session: AsyncSession,
):
    """GIVEN a never-verified PRM PDL, a verified PRM PDL and a non-PRM PDL
    WHEN the verification candidates are listed
    THEN only the never-verified PRM PDL is picked by default, both PRM PDLs
    when forced, and the skipped count is derived from the PRM total."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    never_verified = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, distributeur=None
    )
    verified = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, **_VERIFIED
    )
    await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, pdl_identifier="LOCAL-1234"
    )

    unverified_rows = await list_prm_electricity_pdl_ids(
        integration_db_session, op_id=op.id, only_unverified=True
    )
    all_rows = await list_prm_electricity_pdl_ids(
        integration_db_session, op_id=op.id, only_unverified=False
    )

    assert [pdl_id for pdl_id, _ in unverified_rows] == [never_verified.id]
    assert {pdl_id for pdl_id, _ in all_rows} == {never_verified.id, verified.id}
    assert await count_prm_electricity_pdls(integration_db_session, op_id=op.id) == 2
