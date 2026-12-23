"""Whether a request may call a write tool (no server, no database)."""

from types import SimpleNamespace

from app.mcp import middleware as middleware_module
from app.mcp.middleware import _token_may_write


def test_no_token_means_no_write(monkeypatch):
    # GIVEN a request with no access token at all
    monkeypatch.setattr(middleware_module, "get_access_token", lambda: None)
    # WHEN a write is attempted
    # THEN it is refused
    assert _token_may_write() is False


def test_a_token_without_the_write_scope_cannot_write(monkeypatch):
    # GIVEN a token granted lecture only
    monkeypatch.setattr(
        middleware_module,
        "get_access_token",
        lambda: SimpleNamespace(scopes=["lecture"]),
    )
    assert _token_may_write() is False


def test_a_token_with_the_write_scope_can_write(monkeypatch):
    # GIVEN a token granted ecriture
    monkeypatch.setattr(
        middleware_module,
        "get_access_token",
        lambda: SimpleNamespace(scopes=["lecture", "ecriture"]),
    )
    assert _token_may_write() is True
