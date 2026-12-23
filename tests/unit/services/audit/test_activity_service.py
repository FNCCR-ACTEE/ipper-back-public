"""Unit tests for activity audit service.

Names (user_name, op_name, entity_name) are denormalized on the audit rows at
write time, so query functions return rows directly without runtime enrichment.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from faker import Faker
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.activity import AuditActivity
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.services.audit.activity import get_activities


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
def sample_organisme(faker_instance):
    """Sample organisme public for testing."""
    from app.enums.type_op import TypeOpEnum

    return OrganismePublic(
        id="123456789",
        nom="Mairie de Paris",
        type_op=TypeOpEnum.commune,
    )


@pytest.fixture
def sample_activity(sample_user, sample_organisme):
    """Sample audit activity for testing (names denormalized on the row)."""
    return AuditActivity(
        id=uuid4(),
        user_id=sample_user.id,
        user_name="John Doe",
        action="CREATE",
        entity_type="batiment",
        entity_id=uuid4(),
        entity_name="École Ferry",
        description="Création du bâtiment École Ferry",
        old_values=None,
        new_values={"nom": "École Ferry"},
        op_id=sample_organisme.id,
        op_name="Mairie de Paris",
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
class TestActivityService:
    """Tests for activity service query functions (no runtime enrichment)."""

    async def test_get_activities_returns_rows_with_denormalized_names(
        self, mock_db_session, sample_activity
    ):
        """GIVEN activities from database carrying denormalized names
        WHEN get_activities is called
        THEN rows are returned as-is, names sourced from the columns
        """
        # GIVEN
        count_result = MagicMock()
        count_result.scalar_one.return_value = 1

        select_result = MagicMock()
        select_result.scalars.return_value.all.return_value = [sample_activity]

        mock_db_session.execute.side_effect = [count_result, select_result]

        # WHEN
        activities, total = await get_activities(mock_db_session)

        # THEN
        assert total == 1
        assert activities == [sample_activity]
        assert activities[0].user_name == "John Doe"
        assert activities[0].op_name == "Mairie de Paris"
        assert activities[0].entity_name == "École Ferry"
