"""Unit tests for HTTP audit log schemas.

Tests Pydantic serialization of PostgreSQL-specific types.
"""

from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from uuid import uuid4

from app.schemas.audit.http import HttpLogResponse


class TestHttpLogResponseSerialization:
    """Tests for HttpLogResponse serialization."""

    def test_serialize_ipv4_address(self):
        """GIVEN an HTTP log with IPv4Address from PostgreSQL INET
        WHEN serializing to HttpLogResponse
        THEN ip_address is converted to string
        """
        # GIVEN - Simulate PostgreSQL INET returning IPv4Address
        log_data = {
            "id": uuid4(),
            "user_id": uuid4(),
            "user_name": "John Doe",
            "method": "GET",
            "path": "/api/v1/batiments",
            "status_code": 200,
            "duration_ms": 150,
            "ip_address": IPv4Address("192.168.1.1"),  # PostgreSQL INET type
            "created_at": datetime.now(UTC),
        }

        # WHEN
        response = HttpLogResponse(**log_data)

        # THEN
        assert response.ip_address == "192.168.1.1"
        assert isinstance(response.ip_address, str)

    def test_serialize_ipv6_address(self):
        """GIVEN an HTTP log with IPv6Address from PostgreSQL INET
        WHEN serializing to HttpLogResponse
        THEN ip_address is converted to string
        """
        # GIVEN - Simulate PostgreSQL INET returning IPv6Address
        log_data = {
            "id": uuid4(),
            "user_id": uuid4(),
            "method": "POST",
            "path": "/api/v1/batiments",
            "status_code": 201,
            "duration_ms": 200,
            "ip_address": IPv6Address("2001:db8::1"),  # PostgreSQL INET type
            "created_at": datetime.now(UTC),
        }

        # WHEN
        response = HttpLogResponse(**log_data)

        # THEN
        assert response.ip_address == "2001:db8::1"
        assert isinstance(response.ip_address, str)

    def test_serialize_string_ip_address(self):
        """GIVEN an HTTP log with string IP address
        WHEN serializing to HttpLogResponse
        THEN ip_address remains a string
        """
        # GIVEN - IP already as string
        log_data = {
            "id": uuid4(),
            "method": "GET",
            "path": "/api/v1/sites",
            "status_code": 200,
            "duration_ms": 100,
            "ip_address": "10.0.0.1",  # Already a string
            "created_at": datetime.now(UTC),
        }

        # WHEN
        response = HttpLogResponse(**log_data)

        # THEN
        assert response.ip_address == "10.0.0.1"
        assert isinstance(response.ip_address, str)

    def test_serialize_none_ip_address(self):
        """GIVEN an HTTP log without IP address
        WHEN serializing to HttpLogResponse
        THEN ip_address is None
        """
        # GIVEN - No IP address
        log_data = {
            "id": uuid4(),
            "method": "DELETE",
            "path": "/api/v1/batiments/123",
            "status_code": 204,
            "duration_ms": 50,
            "ip_address": None,
            "created_at": datetime.now(UTC),
        }

        # WHEN
        response = HttpLogResponse(**log_data)

        # THEN
        assert response.ip_address is None
