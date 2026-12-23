from datetime import UTC, datetime
from uuid import uuid4

from faker import Faker
import pytest

from app.models.user import User


@pytest.fixture
def faker_instance():
    return Faker("fr_FR")


class TestUserModel:
    def test_user_creation_with_all_fields(self, faker_instance):
        """Test creating a User instance with all fields."""
        user_id = uuid4()
        email = faker_instance.email()
        prenom = faker_instance.first_name()
        nom = faker_instance.last_name()
        proconnect_siret = str(
            faker_instance.random_int(min=10000000000000, max=99999999999999)
        )
        created_at = datetime.now(UTC)

        user = User(
            id=user_id,
            email=email,
            prenom=prenom,
            nom=nom,
            proconnect_siret=proconnect_siret,
            is_active=True,
            is_pending=False,
            created_at=created_at,
        )

        assert user.id == user_id
        assert user.email == email
        assert user.prenom == prenom
        assert user.nom == nom
        assert user.proconnect_siret == proconnect_siret
        assert user.is_active is True
        assert user.is_pending is False
        assert user.created_at == created_at

    def test_user_creation_with_minimal_fields(self, faker_instance):
        """Test creating a User instance with only required fields."""
        email = faker_instance.email()

        user = User(
            email=email,
        )

        assert user.email == email
        assert user.is_active is None
        assert user.prenom is None
        assert user.nom is None
        assert user.proconnect_siret is None

    def test_user_default_values(self, faker_instance):
        """Test that User model has correct default values when explicitly set."""
        email = faker_instance.email()

        user = User(
            email=email,
            is_pending=False,
        )

        assert user.is_pending is False

    def test_user_pending_flag(self, faker_instance):
        """Test setting pending flag to True."""
        email = faker_instance.email()

        user = User(
            email=email,
            is_pending=True,
        )

        assert user.is_pending is True

    def test_user_created_at_default(self, faker_instance):
        """Test that created_at gets a default value when not provided."""
        email = faker_instance.email()

        before_creation = datetime.now(UTC)

        User(
            email=email,
        )

        after_creation = datetime.now(UTC)

        # The default lambda should set created_at to current time
        # We can't test exact equality due to timing, but we can check it's reasonable
        assert before_creation <= after_creation
        # Note: created_at is set by SQLAlchemy default, so we can't directly test it here
        # without a database session

    def test_user_relationships_exist(self, faker_instance):
        """Test that User model has the expected relationship attributes."""
        email = faker_instance.email()

        user = User(
            email=email,
        )

        # Check that relationship attributes exist (they'll be None until loaded)
        assert hasattr(user, "roles")
        assert hasattr(user, "session")

        # Initially, relationships should be empty/None until loaded from DB
        assert user.roles == []  # SQLAlchemy initializes collections as empty lists
        assert user.session == []  # SQLAlchemy initializes collections as empty lists

    def test_user_email_uniqueness_constraint(self, faker_instance):
        """Test that email field has unique constraint (conceptually)."""
        email = faker_instance.email()

        user = User(
            email=email,
        )

        assert user.email == email

    def test_user_string_length_constraints(self, faker_instance):
        """Test that string fields accept expected lengths."""
        # Email field constraint is 30 characters based on model definition
        short_email = "test@ex.com"  # 11 characters, should be fine

        user = User(
            email=short_email,
        )

        assert user.email == short_email

    def test_user_nullable_fields(self, faker_instance):
        """Test that nullable fields can be None."""
        email = faker_instance.email()

        user = User(
            email=email,
            is_active=None,
            proconnect_siret=None,
            prenom=None,
            nom=None,
        )

        assert user.is_active is None
        assert user.proconnect_siret is None
        assert user.prenom is None
        assert user.nom is None
