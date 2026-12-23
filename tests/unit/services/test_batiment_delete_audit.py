"""Unit tests for the audit trail of a batiment deletion: batiment snapshot
(IS-1278) and PDLs deleted with it (IS-1846)."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_UNLINK, ENTITY_BATIMENT, ENTITY_PDL
from app.models.batiment import Batiment
from app.services.batiment import delete_batiment
from app.services.distribution_pdl import DistributionRowSnapshot


@pytest.fixture
def mock_db():
    db = AsyncMock(spec=AsyncSession)
    delete_result = MagicMock()
    delete_result.rowcount = 1
    db.execute.return_value = delete_result
    return db


def _make_batiment(site_id):
    batiment = MagicMock(spec=Batiment)
    batiment.id = uuid4()
    batiment.nom = "Bâtiment Alpha"
    batiment.site_id = site_id
    return batiment


@pytest.mark.asyncio
class TestDeleteBatimentPdlDeletionAudit:
    @patch("app.services.batiment.emit_dissociation_audits", new_callable=AsyncMock)
    @patch("app.services.batiment.log_pdl_link_audit", new_callable=AsyncMock)
    @patch("app.services.batiment.log_delete_audit", new_callable=AsyncMock)
    @patch(
        "app.services.batiment.site_service.recompute_site_computed_fields",
        new_callable=AsyncMock,
    )
    @patch("app.services.batiment.snapshot_pdls_for_deletion", new_callable=AsyncMock)
    @patch("app.services.batiment.load_distribution_rows", new_callable=AsyncMock)
    @patch("app.services.batiment.load_pdl_identifiers", new_callable=AsyncMock)
    @patch("app.services.batiment.load_site_names", new_callable=AsyncMock)
    @patch("app.services.batiment._check_pdl_deletion_conflict", new_callable=AsyncMock)
    @patch(
        "app.services.batiment.get_pdl_ids_attached_to_batiments",
        new_callable=AsyncMock,
    )
    @patch("app.services.batiment._load_parent_site_context", new_callable=AsyncMock)
    @patch(
        "app.services.batiment.extract_values", return_value={"nom": "Bâtiment Alpha"}
    )
    async def test_logs_pdl_delete_with_snapshot_and_unlink_per_row(
        self,
        _mock_extract,
        mock_parent_ctx,
        mock_attached,
        mock_conflict,
        mock_site_names,
        mock_pdl_identifiers,
        mock_rows,
        mock_snapshot,
        mock_recompute,
        mock_log_delete,
        mock_log_link,
        mock_emit,
        mock_db,
    ):
        """GIVEN a PDL attached only to the batiment, listed in deletePdlIds
        WHEN the batiment is deleted
        THEN the batiment DELETE audit carries its snapshot (columns + RNB +
        distribution), the DELETE PDL audit carries the full PDL snapshot
        (distribution + counts) and one UNLINK per distribution row is logged."""
        site_id, pdl_id = uuid4(), uuid4()
        batiment = _make_batiment(site_id)
        mock_parent_ctx.return_value = ("Site A", "123456789", "Mairie de Test")
        mock_attached.return_value = {pdl_id}
        mock_site_names.return_value = {site_id: "Site A"}
        mock_pdl_identifiers.return_value = {pdl_id: "14250002814847"}
        row = DistributionRowSnapshot(
            id=uuid4(),
            pdl_id=pdl_id,
            site_id=site_id,
            batiment_id=batiment.id,
            percentage=100,
        )
        mock_rows.return_value = [row]
        # The RNB query of the batiment snapshot (the DELETE result is reused)
        mock_db.execute.return_value.all.return_value = [(batiment.id, "RNB0002")]
        old_values = {
            "pdl_identifier": "14250002814847",
            "distribution_pdls": [
                {
                    "site_id": str(site_id),
                    "site_name": "Site A",
                    "batiment_id": str(batiment.id),
                    "percentage": 100,
                }
            ],
            "consommations_count": 36,
            "livraisons_count": 0,
        }
        mock_snapshot.return_value = [
            {
                "pdl_id": pdl_id,
                "pdl_name": "14250002814847",
                "old_values": old_values,
                "rows": [row],
            }
        ]

        outcome = await delete_batiment(mock_db, batiment, delete_pdl_ids=[pdl_id])

        mock_conflict.assert_awaited_once_with(mock_db, batiment.id, {pdl_id})
        mock_db.commit.assert_awaited_once()
        assert outcome.pdls_supprimes == [pdl_id]
        assert outcome.pdls_dissocies == []
        assert outcome.pdls_orphelins == []
        assert outcome.pdls_bascules_mode_site == []

        mock_rows.assert_awaited_once_with(mock_db, {pdl_id})
        mock_pdl_identifiers.assert_awaited_once_with(mock_db, {pdl_id})
        # The rows loaded once above are handed to the PDL snapshot
        mock_snapshot.assert_awaited_once_with(
            mock_db, {pdl_id}, {site_id: "Site A"}, [row]
        )
        assert mock_log_delete.await_count == 2
        batiment_call, pdl_call = mock_log_delete.await_args_list
        assert batiment_call.kwargs["entity_type"] == ENTITY_BATIMENT
        assert batiment_call.kwargs["entity_id"] == batiment.id
        assert batiment_call.kwargs["parent_entity_id"] == site_id
        assert batiment_call.kwargs["old_values"] == {
            "nom": "Bâtiment Alpha",
            "rnbs": ["RNB0002"],
            "distribution_pdls": [
                {
                    "pdl_id": str(pdl_id),
                    "pdl_identifier": "14250002814847",
                    "percentage": 100,
                }
            ],
        }
        assert pdl_call.kwargs == {
            "entity_type": ENTITY_PDL,
            "entity_id": pdl_id,
            "entity_name": "14250002814847",
            "old_values": old_values,
            "op_id": "123456789",
            "op_name": "Mairie de Test",
        }
        mock_log_link.assert_awaited_once_with(
            action=ACTION_UNLINK,
            site_id=site_id,
            pdl_id=pdl_id,
            pdl_identifier="14250002814847",
            batiment_id=batiment.id,
            op_id="123456789",
            op_name="Mairie de Test",
            site_name="Site A",
        )
        mock_emit.assert_awaited_once()

    @patch("app.services.batiment.emit_dissociation_audits", new_callable=AsyncMock)
    @patch("app.services.batiment.log_delete_audit", new_callable=AsyncMock)
    @patch(
        "app.services.batiment.site_service.recompute_site_computed_fields",
        new_callable=AsyncMock,
    )
    @patch("app.services.batiment.snapshot_pdls_for_deletion", new_callable=AsyncMock)
    @patch("app.services.batiment.load_pdl_identifiers", new_callable=AsyncMock)
    @patch("app.services.batiment.load_site_names", new_callable=AsyncMock)
    @patch(
        "app.services.batiment.get_pdl_ids_attached_to_batiments",
        new_callable=AsyncMock,
    )
    @patch("app.services.batiment._load_parent_site_context", new_callable=AsyncMock)
    @patch("app.services.batiment.extract_values", return_value={})
    async def test_returns_none_and_logs_nothing_when_batiment_missing(
        self,
        _mock_extract,
        mock_parent_ctx,
        mock_attached,
        mock_site_names,
        mock_pdl_identifiers,
        mock_snapshot,
        mock_recompute,
        mock_log_delete,
        mock_emit,
        mock_db,
    ):
        mock_parent_ctx.return_value = (None, None, None)
        mock_attached.return_value = set()
        mock_site_names.return_value = {}
        mock_pdl_identifiers.return_value = {}
        mock_snapshot.return_value = []
        mock_db.execute.return_value.rowcount = 0

        outcome = await delete_batiment(mock_db, _make_batiment(uuid4()))

        assert outcome is None
        mock_log_delete.assert_not_awaited()
        mock_emit.assert_not_awaited()
