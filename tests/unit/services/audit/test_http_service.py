"""Unit tests for HTTP audit service.

user_name is denormalized on the audit_http_log rows at write time, so query
functions return rows directly without runtime enrichment.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from faker import Faker
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.http import AuditHttpLog
from app.models.user import User
from app.services.audit.http import get_http_logs


@pytest.fixture
def mock_db_session():
    """Mock async database session."""
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def faker_instance():
    """Faker instance for generating test data."""
    return Faker("fr_FR")


@pytest.fixture
def sample_user(faker_instance):
    """Sample user for testing."""
    return User(
        id=uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
    )


@pytest.fixture
def sample_http_log(sample_user):
    """Sample HTTP audit log for testing (user_name denormalized on the row)."""
    return AuditHttpLog(
        id=uuid4(),
        user_id=sample_user.id,
        user_name="John Doe",
        method="GET",
        path="/api/v1/batiments",
        query_params="page=1",
        status_code=200,
        duration_ms=150,
        ip_address="192.168.1.1",
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
class TestHttpService:
    """Tests for HTTP service query functions (no runtime enrichment)."""

    async def test_get_http_logs_returns_rows_with_denormalized_name(
        self, mock_db_session, sample_http_log
    ):
        """GIVEN HTTP logs from database carrying a denormalized user_name
        WHEN get_http_logs is called
        THEN rows are returned as-is, name sourced from the column
        """
        # GIVEN
        count_result = MagicMock()
        count_result.scalar_one.return_value = 1

        select_result = MagicMock()
        select_result.scalars.return_value.all.return_value = [sample_http_log]

        mock_db_session.execute.side_effect = [count_result, select_result]

        # WHEN
        logs, total = await get_http_logs(mock_db_session)

        # THEN
        assert total == 1
        assert logs == [sample_http_log]
        assert logs[0].user_name == "John Doe"
