"""The rules of the OAuth authorizations of the MCP clients (pure, no database)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.enums.mcp_authorization_status import McpAuthorizationStatusEnum
from app.exceptions.mcp_authorization import (
    McpAuthorizationAdminRequiredError,
    McpAuthorizationRevokedError,
)
from app.services.mcp_authorization import (
    assert_can_manage_authorization,
    bounded_client_name,
    check_authorization_usable,
    compute_status,
    effective_scopes,
)


NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


def _authorization(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        **(
            {
                "revoked_at": None,
                "reauthorized_at": None,
                "user_id": "owner",
                "scopes": ["lecture", "ecriture"],
            }
            | overrides
        )
    )


def test_an_active_authorization_is_usable():
    # GIVEN an authorization that was never revoked
    # WHEN the rule is checked
    # THEN nothing is raised
    check_authorization_usable(_authorization())


@pytest.mark.parametrize(
    "authorization",
    [
        pytest.param(_authorization(revoked_at=NOW), id="revoked"),
        pytest.param(None, id="missing"),
    ],
)
def test_a_revoked_or_missing_authorization_refuses_the_token(authorization):
    # GIVEN a revoked authorization, or none at all
    # WHEN the rule is checked
    # THEN the token is refused
    with pytest.raises(McpAuthorizationRevokedError):
        check_authorization_usable(authorization)


def test_status_is_derived_from_the_revocation_date():
    # GIVEN an active and a revoked authorization
    # WHEN their status is computed
    # THEN it follows the revocation date
    assert compute_status(_authorization()) is McpAuthorizationStatusEnum.active
    assert (
        compute_status(_authorization(revoked_at=NOW))
        is McpAuthorizationStatusEnum.revoked
    )


def _user(user_id: str, *, admin: bool) -> SimpleNamespace:
    """A user as the permission engine sees it: a global ipper_admin or nobody."""
    roles = {"global": SimpleNamespace(role="ipper_admin")} if admin else {}
    return SimpleNamespace(id=user_id, roles=roles)


def test_one_manages_ones_own_authorizations():
    # GIVEN the owner of an authorization, without any admin role
    # WHEN they act on it
    # THEN nothing is raised
    assert_can_manage_authorization(_user("owner", admin=False), _authorization())


def test_another_user_without_the_admin_role_is_refused(monkeypatch):
    # GIVEN a user who is not the owner and not ipper_admin
    monkeypatch.setattr(
        "app.services.mcp_authorization.is_mcp_admin", lambda user: False
    )
    # WHEN they act on the authorization
    # THEN they are refused
    with pytest.raises(McpAuthorizationAdminRequiredError):
        assert_can_manage_authorization(_user("other", admin=False), _authorization())


def test_an_admin_manages_every_authorization(monkeypatch):
    # GIVEN an ipper_admin who is not the owner
    monkeypatch.setattr(
        "app.services.mcp_authorization.is_mcp_admin", lambda user: True
    )
    # WHEN they act on the authorization
    # THEN nothing is raised
    assert_can_manage_authorization(_user("other", admin=True), _authorization())


def test_a_token_issued_before_the_last_revocation_is_refused():
    # GIVEN a client authorized again after a revocation
    authorization = _authorization(reauthorized_at=NOW)
    # WHEN a token issued before that is checked
    # THEN it is refused, while a token issued after passes
    with pytest.raises(McpAuthorizationRevokedError):
        check_authorization_usable(authorization, NOW - timedelta(seconds=1))
    check_authorization_usable(authorization, NOW)
    check_authorization_usable(authorization, NOW + timedelta(hours=1))


def test_the_effective_scopes_are_those_of_the_token_within_the_authorization():
    # GIVEN a token issued with both scopes on a client since granted lecture only
    # WHEN the effective scopes are computed
    # THEN the write scope is gone, and nothing unknown gets in
    assert effective_scopes(
        _authorization(scopes=["lecture"]), ["lecture", "ecriture", "admin"]
    ) == ["lecture"]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        pytest.param("Claude Code", "Claude Code", id="kept"),
        pytest.param("  Claude  ", "Claude", id="trimmed"),
        pytest.param("x" * 300, "x" * 100, id="capped"),
        pytest.param("   ", None, id="blank: none"),
        pytest.param(None, None, id="absent: none"),
    ],
)
def test_the_declared_client_name_is_bounded(declared, expected):
    assert bounded_client_name(declared) == expected
