import pytest
from sqlalchemy import ARRAY, DOUBLE_PRECISION, CheckConstraint, create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic


@pytest.fixture
def in_memory_db():
    """Create an in-memory SQLite database for testing."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    return session_factory()


@pytest.fixture
def valid_organisme_data():
    """Sample valid data for creating an OrganismePublic."""
    return {
        "id": "123456789",
        "nom": "Test Commune",
        "type_op": TypeOpEnum.commune,
    }


class TestOrganismePublicModel:
    def test_create_organisme_public_with_required_fields(self, valid_organisme_data):
        """Test creating an OrganismePublic with only required fields."""
        organisme = OrganismePublic(**valid_organisme_data)

        assert organisme.nom == valid_organisme_data["nom"]
        assert organisme.type_op == valid_organisme_data["type_op"]
        assert organisme.id == valid_organisme_data["id"]
        assert organisme.siren == valid_organisme_data["id"]

    def test_organisme_public_timestamps(self, valid_organisme_data):
        """Test that timestamps are properly set."""
        organisme = OrganismePublic(**valid_organisme_data)

        # Note: These will be set by the database, not the model
        assert organisme.created_at is None  # Set by server_default
        assert organisme.updated_at is None  # Set by server_default

    def test_organisme_public_type_op_enum(self, valid_organisme_data):
        """Test different TypeOpEnum values."""
        for type_op in TypeOpEnum:
            data = valid_organisme_data.copy()
            data["type_op"] = type_op

            organisme = OrganismePublic(**data)
            assert organisme.type_op == type_op

    def test_organisme_public_string_representation(self, valid_organisme_data):
        """Test string representation of the model."""
        organisme = OrganismePublic(**valid_organisme_data)

        # The model doesn't define __str__ or __repr__, so this will be the default
        assert "OrganismePublic" in str(organisme)

    def test_organisme_public_table_name(self):
        """Test that the table name is correctly set."""
        assert OrganismePublic.__tablename__ == "organisme_public"

    def test_organisme_public_table_args(self):
        """Test that table args are correctly set."""
        bbox_constraint, table_kwargs = OrganismePublic.__table_args__
        assert table_kwargs["extend_existing"] is True
        assert table_kwargs["comment"]
        assert isinstance(bbox_constraint, CheckConstraint)

    def test_organisme_public_invalid_type_op_string(self, valid_organisme_data):
        """Test creating organisme with invalid string type_op value."""
        data = valid_organisme_data.copy()
        data["type_op"] = "INVALID_TYPE"

        # SQLAlchemy doesn't validate enum at model creation, only at DB level
        organisme = OrganismePublic(**data)
        assert organisme.type_op == "INVALID_TYPE"

    def test_organisme_public_with_required_fields_only(self):
        """Test creating organisme with only required fields."""
        # SQLAlchemy models don't enforce required fields at creation time
        # They are enforced at database level with nullable=False
        organisme = OrganismePublic(
            id="123456789",
            nom="Test Commune",
            type_op=TypeOpEnum.commune,
        )

        assert organisme.id == "123456789"
        assert organisme.nom == "Test Commune"
        assert organisme.type_op == TypeOpEnum.commune
        assert organisme.siren == "123456789"

    def test_organisme_public_centroide_field_is_removed(self):
        """Test that the legacy centroide column no longer exists."""
        assert "centroide" not in OrganismePublic.__table__.c

    def test_organisme_public_bbox_defaults_to_none(self, valid_organisme_data):
        """Test that bbox is optional and defaults to None."""
        organisme = OrganismePublic(**valid_organisme_data)

        assert organisme.bbox is None

    def test_organisme_public_bbox_accepts_four_float_values(
        self, valid_organisme_data
    ):
        """Test that bbox accepts an array of four float values."""
        data = valid_organisme_data.copy()
        data["bbox"] = [2.0, 48.0, 3.0, 49.0]

        organisme = OrganismePublic(**data)

        assert organisme.bbox == [2.0, 48.0, 3.0, 49.0]

    def test_organisme_public_bbox_column_type(self):
        """Test that bbox is a nullable ARRAY of double precision values."""
        bbox_column = OrganismePublic.__table__.c.bbox

        assert isinstance(bbox_column.type, ARRAY)
        assert isinstance(bbox_column.type.item_type, DOUBLE_PRECISION)
        assert bbox_column.nullable is True

    def test_organisme_public_bbox_check_constraint(self):
        """Test that bbox is constrained to exactly four elements when set."""
        constraint_names = {
            constraint.name
            for constraint in OrganismePublic.__table__.constraints
            if isinstance(constraint, CheckConstraint)
        }

        assert "ck_organisme_public_bbox_has_4_elements" in constraint_names
