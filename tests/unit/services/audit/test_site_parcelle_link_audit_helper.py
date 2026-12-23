"""Unit tests for the site-carried audit helpers.

- ``log_site_parcelle_link_audit``: a parcelle LINK/UNLINK is recorded as a
  site event (entity_type='site', no parent): the parcelle is not an audited
  entity, ``new_values`` names it.
- ``log_site_verification_audit``: the Brouillon -> Vérifié transition is
  recorded as a STATUS_CHANGE site event.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import (
    ACTION_LINK,
    ACTION_STATUS_CHANGE,
    ACTION_UNLINK,
    ENTITY_SITE,
)
from app.services.audit.helper import (
    log_site_parcelle_link_audit,
    log_site_verification_audit,
)


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"


@pytest.mark.asyncio
class TestLogSiteParcelleLinkAudit:
    async def test_link_is_site_event_without_parent(self):
        site_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_site_parcelle_link_audit(
                action=ACTION_LINK,
                site_id=site_id,
                reference_cadastrale="940800000O0247",
                site_name="École Ferry",
                op_id="219400801",
                op_name="Mairie de Test",
            )

        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_LINK
        assert kwargs["entity_type"] == ENTITY_SITE
        assert kwargs["entity_id"] == site_id
        assert kwargs["entity_name"] == "École Ferry"
        assert kwargs["new_values"] == {"reference_cadastrale": "940800000O0247"}
        assert kwargs["op_id"] == "219400801"
        assert kwargs["op_name"] == "Mairie de Test"
        assert "parent_entity_id" not in kwargs
        assert kwargs["description"] == (
            "Rattachement de la parcelle '940800000O0247' au site 'École Ferry'"
        )

    async def test_unlink_description(self):
        site_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_site_parcelle_link_audit(
                action=ACTION_UNLINK,
                site_id=site_id,
                reference_cadastrale="940800000O0247",
            )

        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_UNLINK
        assert kwargs["entity_name"] is None
        assert kwargs["description"] == (
            f"Détachement de la parcelle '940800000O0247' du site '{site_id}'"
        )

    async def test_rejects_other_actions(self):
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            with pytest.raises(ValueError):
                await log_site_parcelle_link_audit(
                    action="UPDATE", site_id=uuid4(), reference_cadastrale="X"
                )
        mock_log.assert_not_called()


@pytest.mark.asyncio
class TestLogSiteVerificationAudit:
    async def test_verification_is_status_change_site_event(self):
        site_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_site_verification_audit(
                site_id=site_id,
                site_name="École Ferry",
                op_id="219400801",
                op_name="Mairie de Test",
            )

        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_STATUS_CHANGE
        assert kwargs["entity_type"] == ENTITY_SITE
        assert kwargs["entity_id"] == site_id
        assert kwargs["entity_name"] == "École Ferry"
        assert kwargs["old_values"] == {"est_verifie": False}
        assert kwargs["new_values"] == {"est_verifie": True}
        assert kwargs["op_id"] == "219400801"
        assert kwargs["op_name"] == "Mairie de Test"
        assert "parent_entity_id" not in kwargs
        assert kwargs["description"] == "Vérification du site 'École Ferry'"

    async def test_description_falls_back_to_site_id(self):
        site_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_site_verification_audit(site_id=site_id)

        _, kwargs = mock_log.call_args
        assert kwargs["entity_name"] is None
        assert kwargs["description"] == f"Vérification du site '{site_id}'"
