"""Unit tests for the shared client IP extraction."""

from unittest.mock import Mock

import pytest

from app.utils.client_ip import get_client_ip


def _request(host: str | None, headers: dict[str, str] | None = None) -> Mock:
    """Build a request whose client host and headers are controlled.

    ``host`` is what uvicorn put in ``scope["client"]``: the TCP peer, or the
    forwarded client when the peer was a trusted proxy.
    """
    request = Mock()
    request.client = None if host is None else Mock(host=host)
    request.headers = headers or {}
    return request


class TestGetClientIp:
    """Addresses are read from the connection, never from a header."""

    def test_returns_the_client_host(self):
        """GIVEN a request whose client host is a valid address
        WHEN get_client_ip is called
        THEN that address is returned."""
        assert get_client_ip(_request("203.0.113.45")) == "203.0.113.45"

    def test_ignores_a_forged_forwarded_header(self):
        """GIVEN an untrusted peer sending a forged X-Forwarded-For
        WHEN get_client_ip is called
        THEN the header is ignored and the real peer is returned.

        This is the core of the fix: uvicorn only rewrites the client when the
        peer is a trusted proxy, and the helper never reads the header itself.
        """
        request = _request("198.51.100.99", headers={"x-forwarded-for": "1.2.3.4"})
        assert get_client_ip(request) == "198.51.100.99"

    def test_returns_the_forwarded_client_when_uvicorn_rewrote_it(self):
        """GIVEN a trusted proxy, so uvicorn replaced the client host
        WHEN get_client_ip is called
        THEN the forwarded client address is returned."""
        request = _request(
            "203.0.113.45",
            headers={"x-forwarded-for": "203.0.113.45, 172.18.0.5"},
        )
        assert get_client_ip(request) == "203.0.113.45"

    @pytest.mark.parametrize(
        "ipv6, expected",
        [
            ("2001:db8::1", "2001:db8::1"),
            ("::1", "::1"),
            ("2001:0db8:0000:0000:0000:0000:0000:0001", "2001:db8::1"),
        ],
    )
    def test_supports_ipv6(self, ipv6, expected):
        """GIVEN an IPv6 client host
        WHEN get_client_ip is called
        THEN the address is returned in its normalized form."""
        assert get_client_ip(_request(ipv6)) == expected

    @pytest.mark.parametrize(
        "invalid",
        [
            "unknown",
            "1.2.3.4.5",
            "203.0.113.45, 172.18.0.5",
            "not-an-ip",
            "x" * 5000,
            "",
        ],
    )
    def test_returns_none_on_anything_that_is_not_an_address(self, invalid):
        """GIVEN a client host that is not a single valid IP address
        WHEN get_client_ip is called
        THEN None is returned, so nothing invalid reaches the inet columns."""
        assert get_client_ip(_request(invalid)) is None

    def test_returns_none_without_a_client(self):
        """GIVEN an ASGI scope carrying no client (a test transport)
        WHEN get_client_ip is called
        THEN None is returned."""
        assert get_client_ip(_request(None)) is None
