"""Unit tests for audit configuration and sanitization utilities.

Tests GDPR-compliant sanitization of sensitive data in audit logs.
"""

from app.utils.sanitization import sanitize_body, sanitize_query_params


class TestSanitizeBody:
    """Tests for sanitize_body() function."""

    def test_sanitize_password_field(self):
        """GIVEN a body with password field
        WHEN sanitize_body is called
        THEN password is redacted
        """
        # GIVEN
        body = {"username": "test", "password": "secret123"}  # pragma: allowlist secret

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {"username": "test", "password": "[REDACTED]"}

    def test_sanitize_token_fields(self):
        """GIVEN a body with various token fields
        WHEN sanitize_body is called
        THEN all token fields are redacted
        """
        # GIVEN
        body = {
            "user": "john",
            "token": "abc123",
            "access_token": "xyz789",
            "refresh_token": "def456",
            "app_token": "ghi012",
        }

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {
            "user": "john",
            "token": "[REDACTED]",
            "access_token": "[REDACTED]",
            "refresh_token": "[REDACTED]",
            "app_token": "[REDACTED]",
        }

    def test_sanitize_api_key_create_response(self):
        """GIVEN an API key create response body carrying the one-time secret
        WHEN sanitize_body is called
        THEN the plaintext `key` secret is redacted while metadata is preserved
        """
        # GIVEN
        body = {
            "id": "f8960bff-9675-4dc6-866f-208aeca105ed",
            "keyPrefix": "ipper_9bc952d1",
            "name": "smoke-test-key",
            "key": "ipper_9bc952d1_3The6bujtw...",  # pragma: allowlist secret
        }

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {
            "id": "f8960bff-9675-4dc6-866f-208aeca105ed",
            "keyPrefix": "ipper_9bc952d1",
            "name": "smoke-test-key",
            "key": "[REDACTED]",
        }

    def test_sanitize_nested_objects(self):
        """GIVEN a body with nested objects containing sensitive data
        WHEN sanitize_body is called
        THEN nested sensitive fields are redacted
        """
        # GIVEN
        body = {
            "user": {
                "username": "test",
                "password": "secret",
            },  # pragma: allowlist secret
            "metadata": {"api_key": "key123"},
        }

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {
            "user": {"username": "test", "password": "[REDACTED]"},
            "metadata": {"api_key": "[REDACTED]"},
        }

    def test_sanitize_lists_of_objects(self):
        """GIVEN a body with lists containing objects with sensitive data
        WHEN sanitize_body is called
        THEN sensitive fields in list items are redacted
        """
        # GIVEN
        body = {
            "users": [
                {"name": "user1", "token": "token1"},
                {"name": "user2", "secret": "secret2"},
            ]
        }

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {
            "users": [
                {"name": "user1", "token": "[REDACTED]"},
                {"name": "user2", "secret": "[REDACTED]"},
            ]
        }

    def test_sanitize_none_body(self):
        """GIVEN None as body
        WHEN sanitize_body is called
        THEN None is returned
        """
        # GIVEN / WHEN
        result = sanitize_body(None)

        # THEN
        assert result is None

    def test_sanitize_case_insensitive(self):
        """GIVEN fields with mixed case sensitive names
        WHEN sanitize_body is called
        THEN redaction is case-insensitive
        """
        # GIVEN
        body = {
            "Password": "secret1",  # pragma: allowlist secret
            "ACCESS_TOKEN": "token1",
            "Api_Key": "key1",
        }

        # WHEN
        result = sanitize_body(body)

        # THEN
        assert result == {
            "Password": "[REDACTED]",
            "ACCESS_TOKEN": "[REDACTED]",
            "Api_Key": "[REDACTED]",
        }


class TestSanitizeQueryParams:
    """Tests for sanitize_query_params() function."""

    def test_sanitize_token_in_query_params(self):
        """GIVEN query params with token
        WHEN sanitize_query_params is called
        THEN token is redacted
        """
        # GIVEN
        query_string = "page=1&token=abc123&limit=10"

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "page=1&token=[REDACTED]&limit=10"

    def test_sanitize_multiple_sensitive_params(self):
        """GIVEN query params with multiple sensitive fields
        WHEN sanitize_query_params is called
        THEN all sensitive fields are redacted
        """
        # GIVEN
        query_string = "user=john&access_token=xyz789&password=secret&page=1"  # pragma: allowlist secret

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "user=john&access_token=[REDACTED]&password=[REDACTED]&page=1"

    def test_sanitize_api_key_in_query_params(self):
        """GIVEN query params with api_key
        WHEN sanitize_query_params is called
        THEN api_key is redacted
        """
        # GIVEN
        query_string = "api_key=secret123&format=json"

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "api_key=[REDACTED]&format=json"

    def test_sanitize_empty_query_string(self):
        """GIVEN empty query string
        WHEN sanitize_query_params is called
        THEN empty string is returned
        """
        # GIVEN / WHEN
        result = sanitize_query_params("")

        # THEN
        assert result == ""

    def test_sanitize_none_query_string(self):
        """GIVEN None as query string
        WHEN sanitize_query_params is called
        THEN None is returned
        """
        # GIVEN / WHEN
        result = sanitize_query_params(None)

        # THEN
        assert result is None

    def test_sanitize_query_params_without_sensitive_data(self):
        """GIVEN query params without sensitive data
        WHEN sanitize_query_params is called
        THEN params remain unchanged
        """
        # GIVEN
        query_string = "page=1&limit=20&sort=name"

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "page=1&limit=20&sort=name"

    def test_sanitize_param_with_equals_in_value(self):
        """GIVEN query param with equals sign in value
        WHEN sanitize_query_params is called
        THEN only first equals is used for split
        """
        # GIVEN
        query_string = "filter=name=john&page=1"

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "filter=name=john&page=1"

    def test_sanitize_authorization_in_query_params(self):
        """GIVEN query params with authorization
        WHEN sanitize_query_params is called
        THEN authorization is redacted
        """
        # GIVEN
        query_string = "authorization=Bearer+xyz123&type=json"

        # WHEN
        result = sanitize_query_params(query_string)

        # THEN
        assert result == "authorization=[REDACTED]&type=json"
