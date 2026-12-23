"""Unit tests for the audit trail of a batiment dissociation plan (IS-1846)."""

from unittest.mock import call, patch
from uuid import uuid4

import pytest

from app.constants.audit import ACTION_LINK, ACTION_UNLINK, ENTITY_PDL
from app.services.distribution_pdl import (
    DistributionRowSnapshot,
    compute_dissociation_plan,
    emit_dissociation_audits,
)


def _row(pdl_id, site_id, batiment_id, percentage):
    return DistributionRowSnapshot(
        id=uuid4(),
        pdl_id=pdl_id,
        site_id=site_id,
        batiment_id=batiment_id,
        percentage=percentage,
    )


@pytest.mark.asyncio
class TestEmitDissociationAudits:
    @patch("app.services.distribution_pdl.log_update_audit")
    @patch("app.services.distribution_pdl.log_pdl_link_audit")
    async def test_case1_logs_one_unlink_per_removed_row(
        self, mock_log_link, mock_log_update
    ):
        pdl, site, b1, b2 = uuid4(), uuid4(), uuid4(), uuid4()
        plans = compute_dissociation_plan(
            [_row(pdl, site, b1, 40), _row(pdl, site, b2, 60)], {b1}
        )

        await emit_dissociation_audits(
            plans,
            pdl_identifiers={pdl: "14250002814847"},
            site_names={site: "Site A"},
            op_id="123456789",
            op_name="Mairie de Test",
        )

        mock_log_link.assert_called_once_with(
            action=ACTION_UNLINK,
            site_id=site,
            pdl_id=pdl,
            pdl_identifier="14250002814847",
            batiment_id=b1,
            op_id="123456789",
            op_name="Mairie de Test",
            site_name="Site A",
        )
        mock_log_update.assert_not_called()

    @patch("app.services.distribution_pdl.log_update_audit")
    @patch("app.services.distribution_pdl.log_pdl_link_audit")
    async def test_case3_logs_unlinks_links_and_full_distribution_update(
        self, mock_log_link, mock_log_update
    ):
        pdl, site_a, site_b = uuid4(), uuid4(), uuid4()
        b1, b2, b3 = uuid4(), uuid4(), uuid4()
        rows = [
            _row(pdl, site_a, b1, 40),
            _row(pdl, site_a, b2, 30),
            _row(pdl, site_b, b3, 30),
        ]
        plans = compute_dissociation_plan(rows, {b1})

        await emit_dissociation_audits(
            plans,
            pdl_identifiers={pdl: "14250002814847"},
            site_names={site_a: "Site A", site_b: "Site B"},
            op_id="123456789",
            op_name="Mairie de Test",
        )

        common = {
            "pdl_id": pdl,
            "pdl_identifier": "14250002814847",
            "op_id": "123456789",
            "op_name": "Mairie de Test",
        }
        assert mock_log_link.call_args_list == [
            call(
                action=ACTION_UNLINK,
                site_id=site_a,
                batiment_id=b1,
                site_name="Site A",
                **common,
            ),
            call(
                action=ACTION_UNLINK,
                site_id=site_a,
                batiment_id=b2,
                site_name="Site A",
                **common,
            ),
            call(
                action=ACTION_UNLINK,
                site_id=site_b,
                batiment_id=b3,
                site_name="Site B",
                **common,
            ),
            call(
                action=ACTION_LINK,
                site_id=site_a,
                batiment_id=None,
                site_name="Site A",
                **common,
            ),
            call(
                action=ACTION_LINK,
                site_id=site_b,
                batiment_id=None,
                site_name="Site B",
                **common,
            ),
        ]
        mock_log_update.assert_called_once()
        kwargs = mock_log_update.call_args.kwargs
        assert kwargs["entity_type"] == ENTITY_PDL
        assert kwargs["entity_id"] == pdl
        assert kwargs["entity_name"] == "14250002814847"
        assert kwargs["old_values"] == {
            "distribution_pdls": [
                {"site_id": str(site_a), "batiment_id": str(b1), "percentage": 40},
                {"site_id": str(site_a), "batiment_id": str(b2), "percentage": 30},
                {"site_id": str(site_b), "batiment_id": str(b3), "percentage": 30},
            ]
        }
        assert kwargs["new_values"] == {
            "distribution_pdls": [
                {"site_id": str(site_a), "batiment_id": None, "percentage": 70},
                {"site_id": str(site_b), "batiment_id": None, "percentage": 30},
            ]
        }
        assert kwargs["op_id"] == "123456789"
        assert "parent_entity_id" not in kwargs

    @patch("app.services.distribution_pdl.log_update_audit")
    @patch("app.services.distribution_pdl.log_pdl_link_audit")
    async def test_aucun_logs_nothing(self, mock_log_link, mock_log_update):
        pdl, site, b1 = uuid4(), uuid4(), uuid4()
        plans = compute_dissociation_plan([_row(pdl, site, None, 100)], {b1})

        await emit_dissociation_audits(plans, {pdl: "x"}, {site: "S"}, None, None)

        mock_log_link.assert_not_called()
        mock_log_update.assert_not_called()
