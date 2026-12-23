"""Unit tests for log_delete_audit (IS-1278).

A DELETE entry must always carry a copy of the deleted object in old_values:
the helper relays the snapshot untouched and refuses a call without one.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import ACTION_DELETE, ENTITY_BATIMENT, ENTITY_SITE
from app.services.audit.helper import log_delete_audit


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"


@pytest.mark.asyncio
class TestLogDeleteAudit:
    async def test_relays_snapshot_in_old_values(self):
        """GIVEN a snapshot of the deleted batiment
        WHEN log_delete_audit is called
        THEN the DELETE entry carries it untouched in old_values, no new_values
        """
        batiment_id, site_id = uuid4(), uuid4()
        snapshot = {"nom": "École Ferry", "surface_plancher": 500, "rnbs": ["ABC"]}

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_delete_audit(
                entity_type=ENTITY_BATIMENT,
                entity_id=batiment_id,
                entity_name="École Ferry",
                old_values=snapshot,
                op_id="123456789",
                op_name="Mairie de Test",
                parent_entity_type=ENTITY_SITE,
                parent_entity_id=site_id,
                parent_entity_name="Site A",
            )

        mock_log.assert_awaited_once()
        kwargs = mock_log.await_args.kwargs
        assert kwargs["action"] == ACTION_DELETE
        assert kwargs["entity_type"] == ENTITY_BATIMENT
        assert kwargs["entity_id"] == batiment_id
        assert kwargs["entity_name"] == "École Ferry"
        assert kwargs["old_values"] is snapshot
        assert kwargs.get("new_values") is None
        assert kwargs["description"] == "Suppression du bâtiment 'École Ferry'"
        assert kwargs["parent_entity_id"] == site_id

    async def test_description_falls_back_to_id_without_name(self):
        """GIVEN a deleted site whose name is unknown (entity_name omitted)
        WHEN log_delete_audit is called with its snapshot
        THEN the description names the UUID and the snapshot is relayed."""
        entity_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_delete_audit(
                entity_type=ENTITY_SITE,
                entity_id=entity_id,
                old_values={"nom": None},
            )

        kwargs = mock_log.await_args.kwargs
        assert kwargs["description"] == f"Suppression du site '{entity_id}'"
        assert kwargs["old_values"] == {"nom": None}

    async def test_refuses_call_without_snapshot(self):
        """GIVEN a call without old_values
        WHEN log_delete_audit is called
        THEN a TypeError is raised and nothing is logged: a DELETE without a
        snapshot is a programming error, not a NULL row."""
        with (
            patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log,
            pytest.raises(TypeError),
        ):
            await log_delete_audit(
                entity_type=ENTITY_SITE,
                entity_id=uuid4(),
                entity_name="Site A",
            )

        mock_log.assert_not_awaited()
