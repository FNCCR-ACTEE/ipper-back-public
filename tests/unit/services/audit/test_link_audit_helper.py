"""Unit tests for log_pdl_link_audit.

A LINK/UNLINK is recorded as a PDL event (entity_type='pdl') parented to the
site, so entity_name describes the PDL and parent_entity_* describes the site.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import (
    ACTION_LINK,
    ACTION_UNLINK,
    ENTITY_PDL,
    ENTITY_SITE,
)
from app.services.audit.helper import log_pdl_link_audit


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"


@pytest.mark.asyncio
class TestLogPdlLinkAudit:
    async def test_link_is_pdl_event_parented_to_site(self):
        """GIVEN a PDL linked to a site
        WHEN log_pdl_link_audit is called with ACTION_LINK
        THEN the event entity is the PDL and its parent is the site
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        # WHEN
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_pdl_link_audit(
                action=ACTION_LINK,
                site_id=site_id,
                pdl_id=pdl_id,
                pdl_identifier="14250002814847",
                op_id="219400801",
                op_name="Mairie de Test",
                site_name="École Ferry",
            )

        # THEN
        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_LINK
        assert kwargs["entity_type"] == ENTITY_PDL
        assert kwargs["entity_id"] == pdl_id
        assert kwargs["entity_name"] == "14250002814847"
        assert kwargs["parent_entity_type"] == ENTITY_SITE
        assert kwargs["parent_entity_id"] == site_id
        assert kwargs["parent_entity_name"] == "École Ferry"
        assert kwargs["new_values"] == {
            "pdl_id": str(pdl_id),
            "pdl_identifier": "14250002814847",
        }

    async def test_link_description_embeds_both_names(self):
        """GIVEN a PDL and a site with known names
        WHEN log_pdl_link_audit is called
        THEN the description names both the PDL and the site
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        # WHEN
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_pdl_link_audit(
                action=ACTION_LINK,
                site_id=site_id,
                pdl_id=pdl_id,
                pdl_identifier="14250002814847",
                site_name="École Ferry",
            )

        # THEN
        _, kwargs = mock_log.call_args
        assert (
            kwargs["description"]
            == "Rattachement du point de livraison '14250002814847' au site 'École Ferry'"
        )

    async def test_unlink_description_uses_detachment_wording(self):
        """GIVEN a PDL unlinked from a site
        WHEN log_pdl_link_audit is called with ACTION_UNLINK
        THEN the description uses the detachment wording with both names
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        # WHEN
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_pdl_link_audit(
                action=ACTION_UNLINK,
                site_id=site_id,
                pdl_id=pdl_id,
                pdl_identifier="14250002814847",
                site_name="École Ferry",
            )

        # THEN
        _, kwargs = mock_log.call_args
        assert kwargs["action"] == ACTION_UNLINK
        assert (
            kwargs["description"]
            == "Détachement du point de livraison '14250002814847' du site 'École Ferry'"
        )
