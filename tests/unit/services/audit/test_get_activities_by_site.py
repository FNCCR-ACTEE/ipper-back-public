"""Unit tests for get_activities_by_site service function.

The service now relies on denormalized parent_entity_id on the audit rows plus a
strict [LINK, UNLINK) windowing of PDL-own events. No runtime name enrichment.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import (
    ACTION_CREATE,
    ACTION_DELETE,
    ACTION_LINK,
    ACTION_UNLINK,
    ACTION_UPDATE,
    ENTITY_BATIMENT,
    ENTITY_PDL,
    ENTITY_SITE,
)
from app.models.audit.activity import AuditActivity
from app.services.audit.activity import get_activities_by_site


BASE_TS = datetime(2026, 1, 1, tzinfo=UTC)


def _make_activity(
    entity_type: str,
    entity_id,
    action: str,
    *,
    created_at: datetime,
    parent_entity_id=None,
    new_values: dict | None = None,
):
    return AuditActivity(
        id=uuid4(),
        user_id=uuid4(),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        parent_entity_id=parent_entity_id,
        new_values=new_values,
        description="",
        created_at=created_at,
    )


def _result_with(activities):
    """Build a db.execute result whose .scalars().all() returns activities."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = activities
    return result


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.mark.asyncio
class TestGetActivitiesBySite:
    async def test_site_parcelle_link_is_listed_and_opens_no_pdl_window(self, mock_db):
        """GIVEN a parcelle LINK carried by the site (no pdl_id in new_values)
        and a PDL-own event later on
        WHEN get_activities_by_site is called
        THEN the LINK is returned as a direct site event and the PDL event
        is NOT surfaced (no window was opened by the parcelle LINK)
        """
        site_id = uuid4()
        pdl_id = uuid4()
        parcelle_link = _make_activity(
            ENTITY_SITE,
            site_id,
            ACTION_LINK,
            created_at=BASE_TS,
            new_values={"reference_cadastrale": "940800000O0247"},
        )
        pdl_update = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_UPDATE,
            created_at=BASE_TS + timedelta(hours=1),
        )
        mock_db.execute.side_effect = [
            _result_with([parcelle_link]),
            _result_with([pdl_update]),
        ]

        result = await get_activities_by_site(mock_db, site_id)

        assert result == [parcelle_link]

    async def test_aggregates_site_and_children_via_parent(self, mock_db):
        """GIVEN site, batiment (parent=site) and a LINK event (parent=site)
        WHEN get_activities_by_site is called
        THEN all direct events are returned, sorted created_at DESC
        """
        # GIVEN
        site_id = uuid4()
        bat_id = uuid4()
        pdl_id = uuid4()

        site_log = _make_activity(
            ENTITY_SITE, site_id, ACTION_CREATE, created_at=BASE_TS
        )
        bat_log = _make_activity(
            ENTITY_BATIMENT,
            bat_id,
            ACTION_UPDATE,
            created_at=BASE_TS + timedelta(hours=1),
            parent_entity_id=site_id,
        )
        link_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS + timedelta(hours=2),
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )

        # Direct query returns the three rows; no PDL-own events exist
        mock_db.execute.side_effect = [
            _result_with([site_log, bat_log, link_log]),
            _result_with([]),
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — all three, most recent first
        assert result == [link_log, bat_log, site_log]

    async def test_excludes_other_sites(self, mock_db):
        """GIVEN no rows for the requested site
        WHEN get_activities_by_site is called
        THEN an empty list is returned (no second query without windows)
        """
        # GIVEN
        site_id = uuid4()
        mock_db.execute.side_effect = [_result_with([])]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN
        assert result == []

    async def test_deleted_batiment_remains_visible_with_name(self, mock_db):
        """GIVEN a DELETE log for a batiment that no longer exists in DB
        WHEN get_activities_by_site is called
        THEN the event is returned with its denormalized entity_name intact
        """
        # GIVEN
        site_id = uuid4()
        deleted_bat_id = uuid4()

        delete_log = _make_activity(
            ENTITY_BATIMENT,
            deleted_bat_id,
            ACTION_DELETE,
            created_at=BASE_TS,
            parent_entity_id=site_id,
        )
        delete_log.entity_name = "Ancien Gymnase"

        mock_db.execute.side_effect = [_result_with([delete_log]), _result_with([])]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN
        assert len(result) == 1
        assert result[0].entity_name == "Ancien Gymnase"

    async def test_pdl_event_within_window_is_included(self, mock_db):
        """GIVEN a PDL linked at T1 and never unlinked
        AND a PDL-own UPDATE at T2 > T1
        WHEN get_activities_by_site is called
        THEN the PDL UPDATE is included (it falls inside the open window)
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        link_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS,
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )
        pdl_update = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_UPDATE,
            created_at=BASE_TS + timedelta(hours=1),
        )

        mock_db.execute.side_effect = [
            _result_with([link_log]),  # direct query
            _result_with([pdl_update]),  # PDL-own events query
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — link + the in-window PDL update
        assert link_log in result
        assert pdl_update in result
        assert len(result) == 2

    async def test_event_in_both_groups_is_not_duplicated(self, mock_db):
        """GIVEN an event returned by both the parent filter and the window filter
        WHEN get_activities_by_site is called
        THEN it appears exactly once (deduplicated by id, a safety net)
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        link_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS,
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )

        # Both queries return the same row → must be merged to a single entry
        mock_db.execute.side_effect = [
            _result_with([link_log]),  # direct query
            _result_with([link_log]),  # PDL-own events query (same row)
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — deduplicated by id, present once
        assert result == [link_log]

    async def test_pdl_links_to_other_sites_do_not_leak(self, mock_db):
        """GIVEN a PDL linked to THIS site and also to ANOTHER site
        WHEN get_activities_by_site is called for THIS site
        THEN only THIS site's LINK is returned; the other site's LINK is absent.

        The windowed PDL-own query must filter on parent_entity_id IS NULL so that
        the same PDL's links to other sites never leak in just because the PDL was
        linked here.
        """
        # GIVEN
        site_id = uuid4()
        other_site_id = uuid4()
        pdl_id = uuid4()

        link_here = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS,
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )
        link_elsewhere = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS + timedelta(minutes=1),
            parent_entity_id=other_site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )

        # Group 1 (parent filter) only returns this site's LINK. Group 2 filters on
        # parent_entity_id IS NULL, so the other site's LINK is excluded at the query
        # level — the mock reflects that by returning no PDL-own rows.
        mock_db.execute.side_effect = [
            _result_with([link_here]),  # direct query (parent = this site)
            _result_with([]),  # PDL-own events (parent IS NULL) → none
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — only this site's LINK; the other site's LINK never appears
        assert result == [link_here]
        assert link_elsewhere not in result

    async def test_pdl_event_outside_window_is_excluded(self, mock_db):
        """GIVEN a PDL linked at T1 then unlinked at T2
        AND a PDL-own UPDATE at T3 > T2 (after the PDL left the site)
        WHEN get_activities_by_site is called
        THEN the PDL UPDATE is excluded; only LINK and UNLINK remain
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        link_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS,
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )
        unlink_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_UNLINK,
            created_at=BASE_TS + timedelta(hours=1),
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )
        pdl_update_after = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_UPDATE,
            created_at=BASE_TS + timedelta(hours=5),
        )

        mock_db.execute.side_effect = [
            _result_with([link_log, unlink_log]),  # direct query
            _result_with([pdl_update_after]),  # PDL-own events query
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — the out-of-window PDL update is dropped
        assert pdl_update_after not in result
        actions = {a.action for a in result}
        assert actions == {ACTION_LINK, ACTION_UNLINK}

    async def test_pdl_create_before_link_is_excluded(self, mock_db):
        """GIVEN a PDL CREATE before its LINK to the site (strict [LINK, UNLINK))
        WHEN get_activities_by_site is called
        THEN the CREATE is excluded; the LINK marks the PDL's arrival
        """
        # GIVEN
        site_id = uuid4()
        pdl_id = uuid4()

        pdl_create = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_CREATE,
            created_at=BASE_TS,  # before the link
        )
        link_log = _make_activity(
            ENTITY_PDL,
            pdl_id,
            ACTION_LINK,
            created_at=BASE_TS + timedelta(hours=1),
            parent_entity_id=site_id,
            new_values={"pdl_id": str(pdl_id), "pdl_identifier": "PDL1"},
        )

        mock_db.execute.side_effect = [
            _result_with([link_log]),  # direct query
            _result_with([pdl_create]),  # PDL-own events query
        ]

        # WHEN
        result = await get_activities_by_site(mock_db, site_id)

        # THEN — only the LINK; the earlier CREATE is not surfaced
        assert result == [link_log]
