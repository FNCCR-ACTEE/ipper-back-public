"""Unit tests for the session service."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
import uuid

from app.models.session import SessionUser
from app.services.session import update_session_tokens


class TestUpdateSessionTokens:
    async def test_token_refresh_keeps_the_login_date(self):
        """GIVEN a session opened by a front login 70 days ago
        WHEN its tokens are rotated by a refresh
        THEN the tokens and expirations change but ``issued_at``, the last
             login date the inactivity email reads, does not move (IS-2226)
        """
        logged_in_at = datetime.now(UTC) - timedelta(days=70)
        session = SessionUser(
            user_id=uuid.uuid4(),
            app_token="old-token",
            refresh_token_hash="old-hash",
            issued_at=logged_in_at,
            expires_at=logged_in_at + timedelta(hours=1),
        )
        db = AsyncMock()
        new_expires_at = datetime.now(UTC) + timedelta(hours=1)
        new_refresh_expires_at = datetime.now(UTC) + timedelta(hours=12)

        result = await update_session_tokens(
            session,
            "new-token",
            "new-hash",
            new_expires_at,
            new_refresh_expires_at,
            db,
        )

        assert result.app_token == "new-token"
        assert result.refresh_token_hash == "new-hash"
        assert result.expires_at == new_expires_at
        assert result.refresh_expires_at == new_refresh_expires_at
        assert result.issued_at == logged_in_at
        db.commit.assert_awaited_once()
