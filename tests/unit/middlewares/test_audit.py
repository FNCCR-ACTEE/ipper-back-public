"""Unit tests for HTTP audit middleware helper functions."""

from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import Request, Response

from app.middlewares.audit import AuditHttpMiddleware


class TestCaptureResponseBody:
    """Tests for _capture_response_body() method."""

    def setup_method(self):
        """Create middleware instance for testing."""
        self.middleware = AuditHttpMiddleware(app=Mock())

    def test_capture_response_body_json_success(self):
        """GIVEN a Response with valid JSON body
        WHEN _capture_response_body is called
        THEN parsed and sanitized JSON is returned
        """
        # GIVEN
        mock_response = Mock()
        mock_response.body = (
            b'{"username": "test", "password": "secret123"}'  # pragma: allowlist secret
        )

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result == {"username": "test", "password": "[REDACTED]"}

    def test_capture_response_body_empty(self):
        """GIVEN a Response with empty body
        WHEN _capture_response_body is called
        THEN None is returned
        """
        # GIVEN
        mock_response = Mock()
        mock_response.body = b""

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is None

    def test_capture_response_body_no_body_attribute(self):
        """GIVEN a Response without body attribute (StreamingResponse)
        WHEN _capture_response_body is called
        THEN None is returned
        """
        # GIVEN
        mock_response = Mock(spec=[])  # No body attribute

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is None

    def test_capture_response_body_truncated(self):
        """GIVEN a Response with body > AUDIT_MAX_BODY_SIZE
        WHEN _capture_response_body is called
        THEN truncated preview is returned with metadata
        """
        # GIVEN
        # Create body larger than 10KB (AUDIT_MAX_BODY_SIZE)
        large_body = b"x" * 20000
        mock_response = Mock()
        mock_response.body = large_body

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is not None
        assert result["_truncated"] is True
        assert result["_size"] == 20000
        assert "_preview" in result
        assert len(result["_preview"]) <= 10000

    def test_capture_response_body_invalid_json(self):
        """GIVEN a Response with non-JSON body
        WHEN _capture_response_body is called
        THEN None is returned
        """
        # GIVEN
        mock_response = Mock()
        mock_response.body = b"Not valid JSON {{"

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is None

    def test_capture_response_body_non_utf8(self):
        """GIVEN a Response with non-UTF8 body
        WHEN _capture_response_body is called
        THEN None is returned gracefully
        """
        # GIVEN
        mock_response = Mock()
        mock_response.body = b"\xff\xfe Invalid UTF-8"

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is None

    def test_capture_response_body_exception_handling(self):
        """GIVEN a Response that raises an exception when accessing body
        WHEN _capture_response_body is called
        THEN None is returned gracefully
        """
        # GIVEN
        mock_response = Mock()
        type(mock_response).body = property(
            lambda self: (_ for _ in ()).throw(Exception("Body error"))
        )

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result is None

    def test_capture_response_body_sanitizes_nested(self):
        """GIVEN a Response with nested sensitive data
        WHEN _capture_response_body is called
        THEN nested sensitive fields are redacted
        """
        # GIVEN
        mock_response = Mock()
        mock_response.body = b'{"user": {"name": "test", "token": "abc123"}}'

        # WHEN
        result = self.middleware._capture_response_body(mock_response)

        # THEN
        assert result == {"user": {"name": "test", "token": "[REDACTED]"}}


class TestDispatchPartnerGetSkipRules:
    """Dispatch GET-skip rules: partner sub-API reads must be audited.

    The partner sub-app is mounted at ``/api/partner``; its read traffic
    is the whole point of the audit ("which API key consulted which data").
    The JWT-side management routes (``/api/v1/partners/keys``) follow the
    regular rule: GET reads are skipped.
    """

    def setup_method(self):
        """Create middleware instance for testing."""
        self.middleware = AuditHttpMiddleware(app=Mock())

    @staticmethod
    def _request(path: str, method: str = "GET") -> Request:
        return Request(
            scope={
                "type": "http",
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [],
                "client": ("127.0.0.1", 1234),
                "server": ("testserver", 80),
            }
        )

    @staticmethod
    def _session_factory(session: MagicMock) -> MagicMock:
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = session
        factory.return_value.__aexit__.return_value = None
        return factory

    async def _dispatch(self, path: str) -> tuple[MagicMock, AsyncMock]:
        """Run dispatch on a GET ``path`` with audit enabled and a mocked DB."""
        session = MagicMock()
        session.commit = AsyncMock()
        call_next = AsyncMock(return_value=Response(content=b"{}"))
        audit_settings = Mock(sql_http_logs=True)

        with (
            patch(
                "app.middlewares.audit.get_audit_settings",
                return_value=audit_settings,
            ),
            patch(
                "app.middlewares.audit.db",
                Mock(session_factory=self._session_factory(session)),
            ),
        ):
            await self.middleware.dispatch(self._request(path), call_next)

        return session, call_next

    async def test_get_on_partner_sub_api_is_audited(self):
        """GIVEN a GET request on the mounted partner sub-API (/api/partner/...)
        WHEN the middleware dispatches it
        THEN an audit HTTP log row is written
        """
        # GIVEN / WHEN
        session, call_next = await self._dispatch("/api/partner/v1/sites")

        # THEN
        call_next.assert_awaited_once()
        session.add.assert_called_once()
        http_log = session.add.call_args.args[0]
        assert http_log.path == "/api/partner/v1/sites"
        assert http_log.method == "GET"

    async def test_get_on_regular_api_is_skipped(self):
        """GIVEN a GET request on the regular JWT API
        WHEN the middleware dispatches it
        THEN no audit HTTP log row is written
        """
        # GIVEN / WHEN
        session, call_next = await self._dispatch("/api/v1/sites")

        # THEN
        call_next.assert_awaited_once()
        session.add.assert_not_called()

    async def test_get_on_partner_keys_management_is_skipped(self):
        """GIVEN a GET on the JWT-side key management routes (/partners/keys)
        WHEN the middleware dispatches it
        THEN it follows the regular GET-skip rule (not partner data traffic)
        """
        # GIVEN / WHEN
        session, call_next = await self._dispatch("/api/v1/partners/keys")

        # THEN
        call_next.assert_awaited_once()
        session.add.assert_not_called()


class TestDispatchExcludedUserPaths:
    """Only the user resource itself is excluded from the HTTP audit.

    ``/api/v1/users…`` carries personal data (profiles, invitations) and stays
    out; the user-scoped resources (``/user-roles``, ``/user-favorites``,
    ``/user-view-filters``) carry none and must be logged, so that their
    ``audit_activity`` events keep a ``request_id`` to correlate with.
    """

    def setup_method(self):
        self.middleware = AuditHttpMiddleware(app=Mock())

    @staticmethod
    def _request(path: str, method: str) -> Request:
        body = b'{"role": "editor"}'

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(
            scope={
                "type": "http",
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
                "client": ("127.0.0.1", 1234),
                "server": ("testserver", 80),
            },
            receive=receive,
        )

    async def _dispatch(self, path: str, method: str) -> MagicMock:
        session = MagicMock()
        session.commit = AsyncMock()
        call_next = AsyncMock(return_value=Response(content=b"{}"))
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = session
        factory.return_value.__aexit__.return_value = None

        with (
            patch(
                "app.middlewares.audit.get_audit_settings",
                return_value=Mock(sql_http_logs=True),
            ),
            patch("app.middlewares.audit.db", Mock(session_factory=factory)),
        ):
            await self.middleware.dispatch(self._request(path, method), call_next)

        call_next.assert_awaited_once()
        return session

    async def test_user_resource_is_excluded(self):
        """GIVEN a write on the user resource (invitation, profile)
        WHEN the middleware dispatches it
        THEN no audit HTTP log row is written (personal data)
        """
        for path in ("/api/v1/users/invite", "/api/v1/users/1234"):
            session = await self._dispatch(path, "POST")
            session.add.assert_not_called()

    async def test_user_scoped_resources_are_audited(self):
        """GIVEN a write on a user-scoped resource (roles, favorites, filters)
        WHEN the middleware dispatches it
        THEN an audit HTTP log row is written with the path
        """
        for path in (
            "/api/v1/user-roles",
            "/api/v1/user-favorites/mine",
            "/api/v1/user-view-filters",
        ):
            session = await self._dispatch(path, "POST")
            session.add.assert_called_once()
            assert session.add.call_args.args[0].path == path


class TestDispatchUploadBodyCapture:
    """Uploads must never be buffered by the audit layer.

    The body capture runs before authentication; buffering a multipart upload
    would hold a full copy of it in memory (the partner site import is the
    first POST on the publicly-exposed sub-app). Only cheap metadata is kept.
    """

    def setup_method(self):
        """Create middleware instance for testing."""
        self.middleware = AuditHttpMiddleware(app=Mock())

    @staticmethod
    def _request(headers: dict[str, str], body: bytes) -> Request:
        sent = False

        async def receive():
            # One-shot: replaying the body would hide a middleware that already
            # consumed it (Request.body() caches), defeating the assertion below.
            nonlocal sent
            if sent:
                return {"type": "http.request", "body": b"", "more_body": False}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(
            scope={
                "type": "http",
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/partner/v1/sites/import",
                "raw_path": b"/api/partner/v1/sites/import",
                "query_string": b"",
                "headers": [
                    (key.lower().encode(), value.encode())
                    for key, value in headers.items()
                ],
                "client": ("127.0.0.1", 1234),
                "server": ("testserver", 80),
            },
            receive=receive,
        )

    async def _dispatch(
        self, headers: dict[str, str], body: bytes
    ) -> tuple[MagicMock, bytes]:
        session = MagicMock()
        session.commit = AsyncMock()
        seen: dict[str, bytes] = {}

        async def call_next(request: Request) -> Response:
            # The handler must still receive the untouched body.
            seen["body"] = await request.body()
            return Response(content=b"{}")

        audit_settings = Mock(sql_http_logs=True)
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = session
        factory.return_value.__aexit__.return_value = None

        with (
            patch(
                "app.middlewares.audit.get_audit_settings",
                return_value=audit_settings,
            ),
            patch(
                "app.middlewares.audit.db",
                Mock(session_factory=factory),
            ),
        ):
            await self.middleware.dispatch(self._request(headers, body), call_next)

        return session, seen["body"]

    async def test_multipart_upload_records_metadata_only(self):
        """GIVEN a multipart POST
        WHEN the middleware dispatches it
        THEN the audit row holds content metadata, not the buffered upload,
             and the endpoint still receives the body
        """
        headers = {
            "content-type": "multipart/form-data; boundary=xyz",
            "content-length": "42",
        }
        body = b"--xyz--\r\n"

        session, forwarded = await self._dispatch(headers, body)

        http_log = session.add.call_args.args[0]
        assert http_log.request_body == {
            "_content_type": "multipart/form-data; boundary=xyz",
            "_content_length": "42",
        }
        assert forwarded == body

    async def test_binary_upload_records_metadata_only(self):
        """GIVEN an application/octet-stream POST
        WHEN the middleware dispatches it
        THEN no body capture is attempted
        """
        session, _ = await self._dispatch(
            {"content-type": "application/octet-stream"}, b"\x00\x01"
        )

        http_log = session.add.call_args.args[0]
        assert http_log.request_body["_content_type"] == "application/octet-stream"

    async def test_json_body_is_still_captured_and_sanitized(self):
        """GIVEN a JSON POST
        WHEN the middleware dispatches it
        THEN the (sanitized) JSON body is captured as before
        """
        session, forwarded = await self._dispatch(
            {"content-type": "application/json"},
            b'{"username": "test", "password": "secret123"}',  # pragma: allowlist secret
        )

        http_log = session.add.call_args.args[0]
        assert http_log.request_body == {
            "username": "test",
            "password": "[REDACTED]",
        }
        assert forwarded == b'{"username": "test", "password": "secret123"}'


class TestProviderAuditRegistration:
    """The partner sub-app must not audit twice."""

    def test_partner_sub_app_has_no_own_audit_middleware(self):
        """GIVEN the partner sub-app built by create_partner_app()
        WHEN its middleware stack is inspected
        THEN it carries no AuditHttpMiddleware: the parent app already wraps
             the mount (a second copy wrote two audit rows per partner call)
        """
        from app.partner_api import create_partner_app

        partner_app = create_partner_app()

        registered = [mw.cls for mw in partner_app.user_middleware]
        assert AuditHttpMiddleware not in registered
