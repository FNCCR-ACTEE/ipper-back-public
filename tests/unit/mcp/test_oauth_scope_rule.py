"""The scopes the OAuth proxy issues to a client, whatever ProConnect answers (no network)."""

from app.mcp.oauth import IpperOAuthProxy, _client_scopes


PROCONNECT_ANSWER = ["openid", "given_name", "usual_name", "email", "uid", "siret"]


def _proxy() -> IpperOAuthProxy:
    """A proxy without its constructor: it would fetch the ProConnect discovery."""
    return IpperOAuthProxy.__new__(IpperOAuthProxy)


def test_the_client_keeps_its_scopes_when_proconnect_answers_with_the_login_scopes():
    # GIVEN an exchange where the client was granted lecture and ecriture
    token = _client_scopes.set(["lecture", "ecriture"])
    try:
        # WHEN ProConnect answers with its own login scopes
        translated = _proxy()._translate_scopes_from_idp(PROCONNECT_ANSWER)
    finally:
        _client_scopes.reset(token)

    # THEN the client's scopes are kept
    assert translated == ["lecture", "ecriture"]


def test_outside_an_exchange_nothing_is_granted():
    # GIVEN no surrounding exchange
    # WHEN ProConnect's scopes are translated
    # THEN the client gets nothing rather than ProConnect's login scopes
    assert _proxy()._translate_scopes_from_idp(PROCONNECT_ANSWER) == []
