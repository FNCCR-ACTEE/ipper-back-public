"""Unit tests for the audit trail of delete_site (IS-1278).

The site DELETE and every PDL deleted with it must carry a copy of the
deleted data in old_values, plus one UNLINK per distribution row of a
deleted PDL (same shape as delete_pdl and the batiment deletion).
"""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_UNLINK, ENTITY_PDL, ENTITY_SITE
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site
from app.services.distribution_pdl import DistributionRowSnapshot
from app.services.site import delete_site


_MOD = "app.services.site"


@pytest.fixture
def mock_db():
    db = AsyncMock(spec=AsyncSession)
    delete_result = MagicMock()
    delete_result.rowcount = 1
    db.execute.return_value = delete_result
    return db


@pytest.fixture
def mocks():
    """Named mocks of the collaborators of delete_site.

    The ones a test reads or configures are exposed by name (``get_site``,
    ``snapshot``, ``log_delete``, ``log_link``, ``emit``); the others are
    only neutralised.
    """
    with ExitStack() as stack:
        named = {
            "emit": patch(f"{_MOD}.emit_dissociation_audits", new_callable=AsyncMock),
            "log_link": patch(f"{_MOD}.log_pdl_link_audit", new_callable=AsyncMock),
            "log_delete": patch(f"{_MOD}.log_delete_audit", new_callable=AsyncMock),
            "snapshot": patch(
                f"{_MOD}.snapshot_pdls_for_deletion", new_callable=AsyncMock
            ),
            "get_site": patch(f"{_MOD}.get_site_by_id", new_callable=AsyncMock),
        }
        neutralised = (
            patch(f"{_MOD}.apply_dissociation_plan", new_callable=AsyncMock),
            patch(f"{_MOD}.load_site_names", new_callable=AsyncMock, return_value={}),
            patch(
                f"{_MOD}.load_pdl_identifiers", new_callable=AsyncMock, return_value={}
            ),
            patch(
                f"{_MOD}.load_distribution_rows",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                f"{_MOD}._get_pdl_ids_shared_with_other_sites",
                new_callable=AsyncMock,
                return_value=set(),
            ),
            patch(
                f"{_MOD}.get_op_name_by_id",
                new_callable=AsyncMock,
                return_value="Mairie",
            ),
            patch(f"{_MOD}.extract_values", return_value={"nom": "Site A"}),
        )
        for p in neutralised:
            stack.enter_context(p)
        yield SimpleNamespace(
            **{name: stack.enter_context(p) for name, p in named.items()}
        )


def _make_site(site_id, pdl_id=None):
    site = MagicMock(spec=Site)
    site.id = site_id
    site.nom = "Site A"
    site.op_id = "123456789"
    site.parcelles = []
    site.batiments = []
    site.distribution_pdls = []
    if pdl_id is not None:
        pdl = MagicMock(spec=PDL)
        pdl.id = pdl_id
        pdl.pdl_identifier = "14250002814847"
        row = MagicMock(spec=DistributionPDL)
        row.pdl_id = pdl_id
        row.site_id = site_id
        row.batiment_id = None
        row.percentage = 100
        row.pdl = pdl
        site.distribution_pdls = [row]
    return site


@pytest.mark.asyncio
class TestDeleteSiteAudit:
    async def test_site_and_deleted_pdl_carry_snapshots(self, mock_db, mocks):
        """GIVEN a site with one PDL listed in deletePdlIds
        WHEN the site is deleted
        THEN the site DELETE carries its snapshot, the PDL DELETE carries the
        PDL snapshot and one UNLINK is logged for its distribution row."""
        site_id, pdl_id = uuid4(), uuid4()
        mocks.get_site.return_value = _make_site(site_id, pdl_id)
        row = DistributionRowSnapshot(
            id=uuid4(), pdl_id=pdl_id, site_id=site_id, batiment_id=None, percentage=100
        )
        pdl_old_values = {
            "pdl_identifier": "14250002814847",
            "distribution_pdls": [
                {
                    "site_id": str(site_id),
                    "site_name": "Site A",
                    "batiment_id": None,
                    "percentage": 100,
                }
            ],
            "consommations_count": 12,
            "livraisons_count": 0,
        }
        mocks.snapshot.return_value = [
            {
                "pdl_id": pdl_id,
                "pdl_name": "14250002814847",
                "old_values": pdl_old_values,
                "rows": [row],
            }
        ]

        result = await delete_site(mock_db, site_id, delete_pdl_ids=[pdl_id])

        assert result.deleted is True
        assert result.pdls_supprimes == [pdl_id]
        mocks.snapshot.assert_awaited_once_with(mock_db, {pdl_id}, {site_id: "Site A"})
        mock_db.commit.assert_awaited_once()

        assert mocks.log_delete.await_count == 2
        site_call, pdl_call = mocks.log_delete.await_args_list
        assert site_call.kwargs["entity_type"] == ENTITY_SITE
        assert site_call.kwargs["entity_id"] == site_id
        assert site_call.kwargs["old_values"] == {
            "nom": "Site A",
            "batiments": [],
            "distribution_pdls": [
                {
                    "pdl_id": str(pdl_id),
                    "site_id": str(site_id),
                    "batiment_id": None,
                    "percentage": 100,
                }
            ],
        }
        assert pdl_call.kwargs == {
            "entity_type": ENTITY_PDL,
            "entity_id": pdl_id,
            "entity_name": "14250002814847",
            "old_values": pdl_old_values,
            "op_id": "123456789",
            "op_name": "Mairie",
        }
        mocks.log_link.assert_awaited_once_with(
            action=ACTION_UNLINK,
            site_id=site_id,
            pdl_id=pdl_id,
            pdl_identifier="14250002814847",
            batiment_id=None,
            op_id="123456789",
            op_name="Mairie",
            site_name="Site A",
        )
        mocks.emit.assert_awaited_once()

    async def test_site_without_pdl_logs_single_delete_with_snapshot(
        self, mock_db, mocks
    ):
        """GIVEN a site without any PDL
        WHEN the site is deleted
        THEN a single DELETE is logged with the site snapshot and no UNLINK."""
        site_id = uuid4()
        mocks.get_site.return_value = _make_site(site_id)
        mocks.snapshot.return_value = []

        result = await delete_site(mock_db, site_id)

        assert result.deleted is True
        mocks.log_delete.assert_awaited_once()
        kwargs = mocks.log_delete.await_args.kwargs
        assert kwargs["entity_type"] == ENTITY_SITE
        assert kwargs["old_values"] == {
            "nom": "Site A",
            "batiments": [],
            "distribution_pdls": [],
        }
        mocks.log_link.assert_not_awaited()

    async def test_missing_site_logs_nothing(self, mock_db, mocks):
        """GIVEN a site id that matches nothing
        WHEN delete_site is called
        THEN nothing is deleted, nothing is logged and nothing is committed."""
        mocks.get_site.return_value = None

        result = await delete_site(mock_db, uuid4())

        assert result.deleted is False
        mocks.log_delete.assert_not_awaited()
        mock_db.commit.assert_not_awaited()
