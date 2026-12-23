"""Activity audit query service for retrieving and analyzing activity logs.

Provides query functions for activity audit log endpoints (IPPER admin only).

Names (user_name, op_name, entity_name, parent_entity_name) are denormalized on
the audit_activity rows at write time, so reads here never enrich at runtime.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import (
    ACTION_LINK,
    ACTION_LOGIN,
    ACTION_UNLINK,
    ENTITY_PDL,
    ENTITY_SITE,
)
from app.models.audit.activity import AuditActivity


async def get_activities(
    db: AsyncSession,
    user_id: UUID | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    op_id: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    page: int = 1,
    page_size: int = 50,
    include_logins: bool = False,
) -> tuple[list[AuditActivity], int]:
    """Get activity audit logs with filtering and pagination.

    Args:
        db: Async DB session
        user_id: Filter by user ID
        action: Filter by action type (CREATE, UPDATE, DELETE, etc.)
        entity_type: Filter by entity type (batiment, site, etc.)
        entity_id: Filter by specific entity ID
        op_id: Filter by organization ID (SIREN)
        start_date: Filter activities after this date
        end_date: Filter activities before this date
        page: Page number (1-indexed)
        page_size: Items per page
        include_logins: Also return LOGIN events. Hidden by default (a login
            is not a business action) unless ``action`` asks for them.

    Returns:
        Tuple of (activities, total_count)
    """
    # Base query
    query = select(AuditActivity)

    # Apply filters
    if user_id:
        query = query.where(AuditActivity.user_id == user_id)
    if action:
        query = query.where(AuditActivity.action == action.upper())
    elif not include_logins:
        query = query.where(AuditActivity.action != ACTION_LOGIN)
    if entity_type:
        query = query.where(AuditActivity.entity_type == entity_type.lower())
    if entity_id:
        query = query.where(AuditActivity.entity_id == entity_id)
    if op_id:
        query = query.where(AuditActivity.op_id == op_id)
    if start_date:
        query = query.where(AuditActivity.created_at >= start_date)
    if end_date:
        query = query.where(AuditActivity.created_at <= end_date)

    # Count total
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar_one()

    # Apply pagination and ordering
    query = query.order_by(AuditActivity.created_at.desc())
    query = query.limit(page_size).offset((page - 1) * page_size)

    # Execute
    result = await db.execute(query)
    activities = list(result.scalars().all())

    return activities, total


async def get_activity_by_id(
    db: AsyncSession, activity_id: UUID
) -> AuditActivity | None:
    """Get a specific activity log by ID.

    Args:
        db: Async DB session
        activity_id: Activity log ID (UUID)

    Returns:
        AuditActivity or None if not found
    """
    stmt = select(AuditActivity).where(AuditActivity.id == activity_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_activities_by_entity(
    db: AsyncSession, entity_type: str, entity_id: UUID
) -> list[AuditActivity]:
    """Get all activity logs for a specific entity.

    Useful for viewing the history of an entity (site, batiment, etc.).

    Args:
        db: Async DB session
        entity_type: Entity type (batiment, site, etc.)
        entity_id: Entity UUID

    Returns:
        List of activities for this entity (can be empty)
    """
    stmt = (
        select(AuditActivity)
        .where(
            AuditActivity.entity_type == entity_type.lower(),
            AuditActivity.entity_id == entity_id,
        )
        .order_by(AuditActivity.created_at)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


def _build_pdl_windows(
    link_events: list[AuditActivity],
) -> dict[UUID, list[tuple[datetime, datetime | None]]]:
    """Reconstruct, per PDL, the time windows during which it was linked to a site.

    Walks the chronologically-ordered LINK/UNLINK events for a single site and
    builds half-open intervals ``[link_ts, unlink_ts)`` per PDL. A LINK with no
    following UNLINK yields an open-ended window (unlink_ts=None). An UNLINK with
    no preceding open LINK is ignored.

    Args:
        link_events: LINK/UNLINK AuditActivity rows for one site, sorted by
            created_at ascending. Each must expose new_values["pdl_id"].

    Returns:
        Mapping pdl_id -> list of (start, end | None) windows.
    """
    windows: dict[UUID, list[tuple[datetime, datetime | None]]] = {}
    open_link: dict[UUID, datetime] = {}

    for event in link_events:
        new_values = event.new_values or {}
        pdl_id_str = new_values.get("pdl_id")
        if not pdl_id_str:
            continue
        pdl_id = UUID(pdl_id_str)

        if event.action == ACTION_LINK:
            # Open a window (ignore a redundant LINK while one is already open)
            open_link.setdefault(pdl_id, event.created_at)
        elif event.action == ACTION_UNLINK:
            start = open_link.pop(pdl_id, None)
            if start is not None:
                windows.setdefault(pdl_id, []).append((start, event.created_at))

    # Any still-open LINK is a window open until now
    for pdl_id, start in open_link.items():
        windows.setdefault(pdl_id, []).append((start, None))

    return windows


def _is_within_windows(
    ts: datetime, windows: list[tuple[datetime, datetime | None]]
) -> bool:
    """Return True if ``ts`` falls within any half-open window ``[start, end)``."""
    for start, end in windows:
        if ts >= start and (end is None or ts < end):
            return True
    return False


def _reconstruct_pdl_windows(
    direct_activities: list[AuditActivity],
) -> dict[UUID, list[tuple[datetime, datetime | None]]]:
    """Build per-PDL link windows from a site's direct activities.

    Filters the LINK/UNLINK events out of the already-loaded direct activities,
    orders them chronologically, and delegates to ``_build_pdl_windows``.
    """
    link_events = [
        a for a in direct_activities if a.action in (ACTION_LINK, ACTION_UNLINK)
    ]
    link_events.sort(key=lambda a: a.created_at)
    return _build_pdl_windows(link_events)


async def get_activities_by_site(
    db: AsyncSession,
    site_id: UUID,
) -> list[AuditActivity]:
    """Get all activity logs related to a site, its batiments, and its PDLs.

    Aggregates two groups, merged and sorted by created_at DESC:

    1. Direct events: anything whose entity IS the site, or whose denormalized
       parent IS the site. This captures site CRUD, batiment CRUD (parent=site),
       and LINK/UNLINK events (entity=pdl, parent=site).
    2. PDL-own events (entity_type='pdl'), but ONLY those that occurred while the
       PDL was linked to THIS site. The link windows are reconstructed from the
       site's LINK/UNLINK events; a PDL event is kept only if its created_at falls
       inside a half-open window [LINK, UNLINK). The PDL's initial CREATE (before
       any LINK) is therefore not surfaced here — the LINK event itself marks the
       PDL's arrival on the site.

    The two groups are merged and deduplicated by id (an event matching both the
    parent filter and the window filter appears once), then sorted created_at DESC.

    Args:
        db: Async DB session
        site_id: Site UUID to aggregate activity for

    Returns:
        List of activities ordered by created_at DESC
    """
    # Group 1: site + children via denormalized parent
    direct_condition = or_(
        (AuditActivity.entity_type == ENTITY_SITE)
        & (AuditActivity.entity_id == site_id),
        AuditActivity.parent_entity_id == site_id,
    )
    direct_result = await db.execute(select(AuditActivity).where(direct_condition))
    direct_activities = list(direct_result.scalars().all())

    # Reconstruct PDL link windows from this site's LINK/UNLINK events
    pdl_windows = _reconstruct_pdl_windows(direct_activities)

    # Group 2: intrinsic PDL events (no parent site), windowed to this site's link
    # periods. Events already parented to a site (LINK/UNLINK and any future
    # site-scoped PDL event) belong to group 1 — including the same PDL's links to
    # OTHER sites, which must not leak here just because the PDL was linked to us.
    windowed_pdl_activities: list[AuditActivity] = []
    if pdl_windows:
        pdl_result = await db.execute(
            select(AuditActivity).where(
                AuditActivity.entity_type == ENTITY_PDL,
                AuditActivity.entity_id.in_(pdl_windows.keys()),
                AuditActivity.parent_entity_id.is_(None),
            )
        )
        for activity in pdl_result.scalars().all():
            windows = pdl_windows.get(activity.entity_id, [])
            if _is_within_windows(activity.created_at, windows):
                windowed_pdl_activities.append(activity)

    # Merge both groups, deduplicating by id: an event captured by both the
    # parent filter and the link-window filter must appear only once. Dedup by
    # construction so adding new PDL event types never reintroduces duplicates.
    by_id: dict[UUID, AuditActivity] = {}
    for activity in direct_activities + windowed_pdl_activities:
        by_id[activity.id] = activity

    return sorted(by_id.values(), key=lambda a: a.created_at, reverse=True)


async def get_activities_by_request(
    db: AsyncSession, request_id: UUID
) -> list[AuditActivity]:
    """Get all activities for a specific HTTP request.

    Useful for correlating business actions with HTTP requests.

    Args:
        db: Async DB session
        request_id: HTTP request ID from audit_http_log

    Returns:
        List of activities for this request (can be empty)
    """
    stmt = (
        select(AuditActivity)
        .where(AuditActivity.request_id == request_id)
        .order_by(AuditActivity.created_at)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())
