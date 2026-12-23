"""The rules that make a presented MCP key usable (pure, no database)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.exceptions.mcp_key import (
    McpAccessDeniedError,
    McpKeyExpiredError,
    McpKeyRevokedError,
    McpKeyUserInactiveError,
)
from app.services.mcp_key import check_key_usable


NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)


def _key(**overrides) -> SimpleNamespace:
    return SimpleNamespace(**({"revoked_at": None, "expires_at": None} | overrides))


def _user(**overrides) -> SimpleNamespace:
    return SimpleNamespace(**({"is_active": True, "is_pending": False} | overrides))


def test_valid_key_of_an_active_account_with_a_global_role_is_usable():
    # GIVEN a live key, an active account and a global role
    # WHEN the rules are checked
    # THEN nothing is raised
    check_key_usable(_key(), _user(), has_global_role=True, now=NOW)


@pytest.mark.parametrize(
    ("key", "user", "has_global_role", "error"),
    [
        pytest.param(
            _key(revoked_at=NOW - timedelta(days=1)),
            _user(),
            True,
            McpKeyRevokedError,
            id="revoked",
        ),
        pytest.param(
            _key(expires_at=NOW),
            _user(),
            True,
            McpKeyExpiredError,
            id="expired at this very second",
        ),
        pytest.param(
            _key(expires_at=NOW - timedelta(hours=1)),
            _user(),
            True,
            McpKeyExpiredError,
            id="expired",
        ),
        pytest.param(
            _key(),
            _user(is_active=False),
            True,
            McpKeyUserInactiveError,
            id="deactivated account",
        ),
        pytest.param(
            _key(),
            _user(is_pending=True),
            True,
            McpKeyUserInactiveError,
            id="account back to pending",
        ),
        pytest.param(
            _key(), _user(), False, McpAccessDeniedError, id="global role lost"
        ),
    ],
)
def test_each_refusal_raises_its_own_error(key, user, has_global_role, error):
    # GIVEN one failing condition
    # WHEN the rules are checked
    # THEN the matching error is raised
    with pytest.raises(error):
        check_key_usable(key, user, has_global_role=has_global_role, now=NOW)


def test_key_expiring_later_is_still_usable():
    # GIVEN a key expiring in the future
    # WHEN the rules are checked now
    # THEN it is usable
    check_key_usable(_key(expires_at=NOW + timedelta(minutes=1)), _user(), True, NOW)


def test_revocation_wins_over_the_other_refusals():
    # GIVEN a key both revoked and expired, owned by a deactivated account
    # WHEN the rules are checked
    # THEN the revocation is what is reported
    with pytest.raises(McpKeyRevokedError):
        check_key_usable(
            _key(revoked_at=NOW, expires_at=NOW - timedelta(days=1)),
            _user(is_active=False),
            has_global_role=False,
            now=NOW,
        )
