"""Unit tests for PDL distribution audit logging in apply_distribution_pdl."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_LINK, ACTION_UNLINK
from app.models.pdl import PDL, DistributionPDL
from app.schemas.pdl import DistributionPDLRequest, DistributionPDLSiteItemRequest
from app.services.pdl import apply_distribution_pdl


def _make_mock_pdl(pdl_id=None, pdl_identifier="14250002814847", op_id="123456789"):
    pdl = MagicMock(spec=PDL)
    pdl.id = pdl_id or uuid4()
    pdl.pdl_identifier = pdl_identifier
    pdl.op_id = op_id
    return pdl


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


def _existing_rows_result(rows):
    """Build a db.execute result whose .scalars().all() returns rows.

    Used for the initial snapshot query in apply_distribution_pdl.
    """
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    return result


def _site_names_result(mapping):
    """Build a db.execute result whose .all() returns (id, nom) tuples.

    Used for the denormalized site-name lookup in apply_distribution_pdl.
    """
    result = MagicMock()
    result.all.return_value = list(mapping.items())
    return result


@pytest.mark.asyncio
class TestApplyDistributionPDLAudit:
    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_update_audit")
    @patch("app.services.pdl.log_pdl_link_audit")
    async def test_logs_link_when_new_site_added(
        self, mock_log_link, mock_log_update, mock_resolve_op, mock_db
    ):
        """GIVEN no existing distribution for a PDL (orphan PDL)
        WHEN apply_distribution_pdl is called with one site assignment
        THEN a single LINK event is logged for that site with denormalized
        context, and neither UNLINK nor UPDATE is emitted (IS-2020)
        """
        # GIVEN
        site_id = uuid4()
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        # execute order: snapshot, delete, site-names lookup
        mock_db.execute.side_effect = [
            _existing_rows_result([]),
            MagicMock(),  # delete
            _site_names_result({site_id: "Site A"}),
        ]

        distribution = DistributionPDLRequest(
            items=[DistributionPDLSiteItemRequest(site_id=site_id, percentage=100)]
        )

        # WHEN
        await apply_distribution_pdl(mock_db, pdl, distribution)

        # THEN
        mock_log_link.assert_called_once_with(
            action=ACTION_LINK,
            site_id=site_id,
            pdl_id=pdl.id,
            pdl_identifier=pdl.pdl_identifier,
            batiment_id=None,
            op_id=str(pdl.op_id),
            op_name="Mairie de Test",
            site_name="Site A",
        )
        mock_log_update.assert_not_called()

    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_pdl_link_audit")
    async def test_logs_unlink_when_site_removed(
        self, mock_log_link, mock_resolve_op, mock_db
    ):
        """GIVEN an existing distribution linking a PDL to a site
        WHEN apply_distribution_pdl is called with an empty distribution
        THEN an UNLINK event is logged for that site with denormalized context
        """
        # GIVEN
        site_id = uuid4()
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        existing_row = MagicMock(spec=DistributionPDL)
        existing_row.site_id = site_id
        existing_row.batiment_id = None
        existing_row.percentage = 100

        # execute order: snapshot, delete, site-names lookup
        mock_db.execute.side_effect = [
            _existing_rows_result([existing_row]),
            MagicMock(),  # delete
            _site_names_result({site_id: "Site A"}),
        ]

        # Empty distribution (remove all)
        distribution = DistributionPDLRequest(items=[])

        # WHEN
        await apply_distribution_pdl(mock_db, pdl, distribution)

        # THEN
        mock_log_link.assert_called_once_with(
            action=ACTION_UNLINK,
            site_id=site_id,
            pdl_id=pdl.id,
            pdl_identifier=pdl.pdl_identifier,
            batiment_id=None,
            op_id=str(pdl.op_id),
            op_name="Mairie de Test",
            site_name="Site A",
        )

    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_update_audit")
    @patch("app.services.pdl.log_pdl_link_audit")
    async def test_no_audit_when_distribution_unchanged(
        self, mock_log_link, mock_log_update, mock_resolve_op, mock_db
    ):
        """GIVEN an existing distribution for a site
        WHEN apply_distribution_pdl is called with the same site at same percentage
        THEN no audit event is logged (neither LINK/UNLINK nor UPDATE)
        """
        # GIVEN
        site_id = uuid4()
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        existing_row = MagicMock(spec=DistributionPDL)
        existing_row.site_id = site_id
        existing_row.batiment_id = None
        existing_row.percentage = 100

        # No changes → empty symmetric diff, site-names lookup is skipped
        # execute order: snapshot, delete
        mock_db.execute.side_effect = [
            _existing_rows_result([existing_row]),
            MagicMock(),  # delete
        ]

        distribution = DistributionPDLRequest(
            items=[DistributionPDLSiteItemRequest(site_id=site_id, percentage=100)]
        )

        # WHEN
        await apply_distribution_pdl(mock_db, pdl, distribution)

        # THEN — same attachment, same percentage: no audit at all
        mock_log_link.assert_not_called()
        mock_log_update.assert_not_called()

    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_update_audit")
    @patch("app.services.pdl.log_pdl_link_audit")
    async def test_logs_update_when_percentage_changes(
        self, mock_log_link, mock_log_update, mock_resolve_op, mock_db
    ):
        """GIVEN an existing distribution linking a PDL to a site at 100%
        WHEN apply_distribution_pdl is called with the same site at 60%
        THEN an UPDATE event is logged (no LINK/UNLINK, the attachment is kept)
        """
        # GIVEN
        site_id = uuid4()
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        existing_row = MagicMock(spec=DistributionPDL)
        existing_row.site_id = site_id
        existing_row.batiment_id = None
        existing_row.percentage = 100

        # Attachment unchanged → no site-names lookup; execute order: snapshot, delete
        mock_db.execute.side_effect = [
            _existing_rows_result([existing_row]),
            MagicMock(),  # delete
        ]

        distribution = DistributionPDLRequest(
            items=[DistributionPDLSiteItemRequest(site_id=site_id, percentage=60)]
        )

        # WHEN
        await apply_distribution_pdl(mock_db, pdl, distribution)

        # THEN — kept attachment, percentage changed: one UPDATE, no LINK/UNLINK
        mock_log_link.assert_not_called()
        mock_log_update.assert_called_once_with(
            entity_type="pdl",
            entity_id=pdl.id,
            entity_name=pdl.pdl_identifier,
            old_values={"percentage": 100},
            new_values={"percentage": 60},
            op_id=str(pdl.op_id),
            op_name="Mairie de Test",
        )
