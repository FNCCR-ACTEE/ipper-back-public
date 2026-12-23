"""Unit tests for log_batiment_rnb_link_audit.

An RNB LINK/UNLINK is recorded as a batiment event parented to its site: the
RNB is not an audited entity, ``new_values`` names it.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import (
    ACTION_LINK,
    ACTION_UNLINK,
    ENTITY_BATIMENT,
    ENTITY_SITE,
)
from app.services.audit.helper import log_batiment_rnb_link_audit


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"


@pytest.mark.asyncio
class TestLogBatimentRnbLinkAudit:
    async def test_link_is_batiment_event_parented_to_site(self):
        batiment_id, site_id = uuid4(), uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_batiment_rnb_link_audit(
                action=ACTION_LINK,
                batiment_id=batiment_id,
                rnb_id="RNB-123",
                batiment_name="Bâtiment A",
                site_id=site_id,
                site_name="École Ferry",
                op_id="219400801",
                op_name="Mairie de Test",
            )

        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_LINK
        assert kwargs["entity_type"] == ENTITY_BATIMENT
        assert kwargs["entity_id"] == batiment_id
        assert kwargs["entity_name"] == "Bâtiment A"
        assert kwargs["new_values"] == {"rnb_id": "RNB-123"}
        assert kwargs["parent_entity_type"] == ENTITY_SITE
        assert kwargs["parent_entity_id"] == site_id
        assert kwargs["parent_entity_name"] == "École Ferry"
        assert kwargs["op_id"] == "219400801"
        assert kwargs["op_name"] == "Mairie de Test"
        assert kwargs["description"] == (
            "Rattachement de l'identifiant RNB 'RNB-123' au bâtiment 'Bâtiment A'"
        )

    async def test_unlink_description_falls_back_to_id(self):
        batiment_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_batiment_rnb_link_audit(
                action=ACTION_UNLINK, batiment_id=batiment_id, rnb_id="RNB-123"
            )

        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_UNLINK
        assert kwargs["entity_name"] is None
        assert kwargs["parent_entity_id"] is None
        assert kwargs["description"] == (
            f"Détachement de l'identifiant RNB 'RNB-123' du bâtiment '{batiment_id}'"
        )

    async def test_rejects_other_actions(self):
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            with pytest.raises(ValueError):
                await log_batiment_rnb_link_audit(
                    action="UPDATE", batiment_id=uuid4(), rnb_id="X"
                )
        mock_log.assert_not_called()
