"""Unit tests for audit logging in delete_pdl (DELETE snapshot + UNLINK per site)."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_UNLINK, ENTITY_PDL
from app.enums.pdl_deletion_motif import PDLDeletionMotifEnum
from app.models.pdl import PDL, DistributionPDL
from app.services.pdl import delete_pdl


def _make_mock_pdl(pdl_id=None, pdl_identifier="14250002814847", op_id="123456789"):
    pdl = MagicMock(spec=PDL)
    pdl.id = pdl_id or uuid4()
    pdl.pdl_identifier = pdl_identifier
    pdl.op_id = op_id
    pdl.armoire_id = None
    return pdl


def _make_distribution_row(site_id, batiment_id=None, percentage=100):
    row = MagicMock(spec=DistributionPDL)
    row.site_id = site_id
    row.batiment_id = batiment_id
    row.percentage = percentage
    return row


def _existing_rows_result(rows):
    """Build a db.execute result whose .scalars().all() returns rows."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    return result


def _site_names_result(mapping):
    """Build a db.execute result whose .all() returns (id, nom) tuples."""
    result = MagicMock()
    result.all.return_value = list(mapping.items())
    return result


def _delete_result(rowcount=1):
    result = MagicMock()
    result.rowcount = rowcount
    return result


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.mark.asyncio
class TestDeletePDLAudit:
    @patch("app.services.pdl.extract_values", return_value={})
    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_pdl_link_audit")
    @patch("app.services.pdl.log_delete_audit")
    async def test_logs_delete_snapshot_and_unlink_per_site(
        self, mock_log_delete, mock_log_link, mock_resolve_op, _mock_extract, mock_db
    ):
        """GIVEN a PDL attached to two sites with consumption data
        WHEN delete_pdl is called with a motif
        THEN a DELETE event is logged with the full snapshot in old_values
        AND one UNLINK event is logged per dissociated distribution row
        """
        # GIVEN
        site_a, site_b = uuid4(), uuid4()
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        # execute order: distribution snapshot, site-names lookup, delete
        mock_db.execute.side_effect = [
            _existing_rows_result(
                [
                    _make_distribution_row(site_a, percentage=40),
                    _make_distribution_row(site_b, percentage=60),
                ]
            ),
            _site_names_result({site_a: "Site A", site_b: "Site B"}),
            _delete_result(rowcount=1),
        ]
        # scalar order: consommations count, livraisons count
        mock_db.scalar.side_effect = [36, 0, 0]

        # WHEN
        success = await delete_pdl(
            mock_db, pdl, motif=PDLDeletionMotifEnum.creation_erreur
        )

        # THEN
        assert success is True
        mock_log_delete.assert_called_once()
        kwargs = mock_log_delete.call_args.kwargs
        assert kwargs["entity_type"] == ENTITY_PDL
        assert kwargs["entity_id"] == pdl.id
        assert kwargs["entity_name"] == pdl.pdl_identifier
        assert kwargs["old_values"]["motif"] == "creation_erreur"
        assert kwargs["old_values"]["consommations_count"] == 36
        assert kwargs["old_values"]["livraisons_count"] == 0
        assert kwargs["old_values"]["distribution_pdls"] == [
            {
                "site_id": str(site_a),
                "site_name": "Site A",
                "batiment_id": None,
                "percentage": 40,
            },
            {
                "site_id": str(site_b),
                "site_name": "Site B",
                "batiment_id": None,
                "percentage": 60,
            },
        ]

        assert mock_log_link.call_count == 2
        unlink_calls = {
            call.kwargs["site_id"]: call.kwargs for call in mock_log_link.call_args_list
        }
        for site_id, site_name in ((site_a, "Site A"), (site_b, "Site B")):
            assert unlink_calls[site_id]["action"] == ACTION_UNLINK
            assert unlink_calls[site_id]["pdl_id"] == pdl.id
            assert unlink_calls[site_id]["pdl_identifier"] == pdl.pdl_identifier
            assert unlink_calls[site_id]["site_name"] == site_name

    @patch("app.services.pdl.extract_values", return_value={})
    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_pdl_link_audit")
    @patch("app.services.pdl.log_delete_audit")
    async def test_no_unlink_and_no_motif_without_sites(
        self, mock_log_delete, mock_log_link, mock_resolve_op, _mock_extract, mock_db
    ):
        """GIVEN a PDL without any attached site nor data
        WHEN delete_pdl is called without motif
        THEN only the DELETE event is logged, without motif key
        """
        # GIVEN
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        # No distribution rows → site-names lookup is skipped
        # execute order: distribution snapshot, delete
        mock_db.execute.side_effect = [
            _existing_rows_result([]),
            _delete_result(rowcount=1),
        ]
        mock_db.scalar.side_effect = [0, 0, 0]

        # WHEN
        success = await delete_pdl(mock_db, pdl)

        # THEN
        assert success is True
        mock_log_link.assert_not_called()
        mock_log_delete.assert_called_once()
        old_values = mock_log_delete.call_args.kwargs["old_values"]
        assert "motif" not in old_values
        assert old_values["distribution_pdls"] == []
        assert old_values["consommations_count"] == 0
        assert old_values["livraisons_count"] == 0

    @patch("app.services.pdl.extract_values", return_value={})
    @patch("app.services.pdl.get_op_name_by_id", new_callable=AsyncMock)
    @patch("app.services.pdl.log_pdl_link_audit")
    @patch("app.services.pdl.log_delete_audit")
    async def test_no_audit_when_nothing_deleted(
        self, mock_log_delete, mock_log_link, mock_resolve_op, _mock_extract, mock_db
    ):
        """GIVEN the DELETE statement matches no row
        WHEN delete_pdl is called
        THEN no audit event is logged and the call reports failure
        """
        # GIVEN
        pdl = _make_mock_pdl()
        mock_resolve_op.return_value = "Mairie de Test"

        mock_db.execute.side_effect = [
            _existing_rows_result([]),
            _delete_result(rowcount=0),
        ]
        mock_db.scalar.side_effect = [0, 0, 0]

        # WHEN
        success = await delete_pdl(mock_db, pdl)

        # THEN
        assert success is False
        mock_log_delete.assert_not_called()
        mock_log_link.assert_not_called()
