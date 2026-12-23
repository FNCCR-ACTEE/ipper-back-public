"""The audit label of an MCP principal (pure, no database)."""

from types import SimpleNamespace

from app.mcp.middleware import MCP_ACTOR_SUFFIX, _actor_name


def _principal(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        **({"display_name": "Jeanne Dupont", "oauth_client_name": None} | overrides)
    )


def test_a_key_principal_gets_the_generic_suffix():
    # GIVEN a user identified by a personal key
    # WHEN the audit label is built
    # THEN it carries the generic MCP suffix
    assert _actor_name(_principal()) == "Jeanne Dupont" + MCP_ACTOR_SUFFIX


def test_an_oauth_principal_names_its_client():
    # GIVEN a user identified through an OAuth client
    # WHEN the audit label is built
    # THEN it names the client
    assert (
        _actor_name(_principal(oauth_client_name="Claude Code"))
        == "Jeanne Dupont (via Claude Code)"
    )


def test_the_label_never_exceeds_the_audit_column():
    # GIVEN a client that declared an oversized name
    # WHEN the audit label is built
    # THEN it is cut to the 255 characters of user_name
    label = _actor_name(_principal(oauth_client_name="x" * 300))
    assert label is not None
    assert len(label) == 255


def test_no_principal_gives_no_label():
    assert _actor_name(None) is None
