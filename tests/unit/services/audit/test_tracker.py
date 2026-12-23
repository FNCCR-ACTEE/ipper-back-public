"""Unit tests for SQL audit tracker helper functions."""

import json
from unittest.mock import Mock

from app.db.audit import _extract_connection_info


class TestExtractConnectionInfo:
    """Tests for _extract_connection_info() function."""

    def test_extract_connection_info_success(self):
        """GIVEN a Connection with valid engine.url
        WHEN _extract_connection_info is called
        THEN connection details are returned as JSON string
        """
        # GIVEN
        mock_url = Mock()
        mock_url.host = "localhost"
        mock_url.port = 5432
        mock_url.database = "test_db"
        mock_url.drivername = "postgresql+asyncpg"

        mock_engine = Mock()
        mock_engine.url = mock_url

        mock_conn = Mock()
        mock_conn.engine = mock_engine

        # WHEN
        result = _extract_connection_info(mock_conn)

        # THEN
        assert result is not None
        assert isinstance(result, str)
        parsed = json.loads(result)
        assert parsed == {
            "host": "localhost",
            "port": 5432,
            "database": "test_db",
            "driver": "postgresql+asyncpg",
        }

    def test_extract_connection_info_with_none_values(self):
        """GIVEN a Connection with None values in URL
        WHEN _extract_connection_info is called
        THEN connection details with None are returned as JSON string
        """
        # GIVEN
        mock_url = Mock()
        mock_url.host = None
        mock_url.port = None
        mock_url.database = "test_db"
        mock_url.drivername = "postgresql"

        mock_engine = Mock()
        mock_engine.url = mock_url

        mock_conn = Mock()
        mock_conn.engine = mock_engine

        # WHEN
        result = _extract_connection_info(mock_conn)

        # THEN
        assert result is not None
        assert isinstance(result, str)
        parsed = json.loads(result)
        assert parsed == {
            "host": None,
            "port": None,
            "database": "test_db",
            "driver": "postgresql",
        }

    def test_extract_connection_info_error_handling(self):
        """GIVEN a Connection that raises an exception when accessing engine
        WHEN _extract_connection_info is called
        THEN None is returned gracefully
        """
        # GIVEN
        mock_conn = Mock()
        # Make engine property raise an exception when accessed
        type(mock_conn).engine = property(
            lambda self: (_ for _ in ()).throw(Exception("Connection error"))
        )

        # WHEN
        result = _extract_connection_info(mock_conn)

        # THEN
        assert result is None

    def test_extract_connection_info_missing_engine(self):
        """GIVEN a Connection without engine attribute
        WHEN _extract_connection_info is called
        THEN None is returned gracefully
        """
        # GIVEN
        mock_conn = Mock(spec=[])  # No attributes

        # WHEN
        result = _extract_connection_info(mock_conn)

        # THEN
        assert result is None
