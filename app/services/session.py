"""Service for user session management operations."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.models.session import SessionUser


async def get_active_user_session(
    user_id: UUID, db: AsyncSession
) -> SessionUser | None:
    """Get the active session for a user."""
    stmt = (
        select(SessionUser)
        .where(SessionUser.user_id == user_id, SessionUser.is_active)
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def invalidate_user_session(user_id: UUID, db: AsyncSession) -> None:
    """Invalidates all active user sessions."""
    stmt = (
        update(SessionUser)
        .where(SessionUser.user_id == user_id, SessionUser.is_active)
        .values(is_active=False)
    )
    await db.execute(stmt)
    await db.commit()


async def save_user_session(
    session_entry: SessionUser, db: AsyncSession
) -> SessionUser:
    """Save new user session and invalidate previous sessions."""
    # Invalider toutes les sessions actives existantes de cet utilisateur
    stmt = (
        update(SessionUser)
        .where(SessionUser.user_id == session_entry.user_id, SessionUser.is_active)
        .values(is_active=False)
    )
    await db.execute(stmt)
    await db.commit()
    session_user = await async_insert_and_commit(db, session_entry)
    return session_user


async def get_session_by_refresh_hash(
    refresh_hash: str, db: AsyncSession
) -> SessionUser | None:
    """Get active session by refresh token hash."""
    stmt = (
        select(SessionUser)
        .where(
            SessionUser.refresh_token_hash == refresh_hash,
            SessionUser.is_active == True,  # noqa: E712
        )
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def update_session_tokens(
    session: SessionUser,
    new_app_token: str,
    new_refresh_hash: str,
    new_expires_at: datetime,
    new_refresh_expires_at: datetime,
    db: AsyncSession,
) -> SessionUser:
    """Update session with new rotated tokens."""
    session.app_token = new_app_token
    session.refresh_token_hash = new_refresh_hash
    session.expires_at = new_expires_at
    session.refresh_expires_at = new_refresh_expires_at
    await db.commit()
    await db.refresh(session)
    return session


async def cleanup_expired_user_sessions(
    user_id: UUID, db: AsyncSession, max_age_days: int = 30
) -> int:
    """Delete inactive sessions older than max_age_days for a specific user.

    Args:
        user_id: The user whose expired sessions should be cleaned up.
        db: Database session.
        max_age_days: Maximum age in days for inactive sessions before deletion.

    Returns:
        Number of deleted sessions.
    """
    cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
    stmt = delete(SessionUser).where(
        SessionUser.user_id == user_id,
        SessionUser.is_active == False,  # noqa: E712
        SessionUser.expires_at < cutoff,
    )
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount
