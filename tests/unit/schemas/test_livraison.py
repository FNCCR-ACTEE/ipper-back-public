"""Unit tests for LivraisonPDL Pydantic schemas.

Tests validation logic for:
- LivraisonCreate: quantity and cost must be positive, stock must be non-negative
- LivraisonUpdate: all fields optional
- LivraisonReplace: all fields required except id/timestamps
- LivraisonResponse: from_attributes validation
"""

from datetime import UTC, date, datetime
from uuid import uuid4

from pydantic import ValidationError
import pytest

from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.livraison_source import LivraisonSourceEnum
from app.schemas.livraison_pdl import (
    LivraisonCreate,
    LivraisonMensuelleProrateeSchema,
    LivraisonReplace,
    LivraisonResponse,
    LivraisonUpdate,
)


class TestLivraisonCreate:
    """Tests for LivraisonCreate schema."""

    def test_valid_livraison_create_all_fields(self):
        """Test valid creation with all fields provided."""
        pdl_id = uuid4()
        livraison = LivraisonCreate(
            pdl_id=pdl_id,
            date_livraison=date(2025, 1, 15),
            quantite_livree=1000.0,
            unit=EnergyStorageUnitEnum.litre,
            cout=1250.50,
            stock_avant_livraison=200.0,
        )
        assert livraison.pdl_id == pdl_id
        assert livraison.date_livraison == date(2025, 1, 15)
        assert livraison.quantite_livree == 1000.0
        assert livraison.unit == EnergyStorageUnitEnum.litre
        assert livraison.cout == 1250.50
        assert livraison.stock_avant_livraison == 200.0

    def test_valid_livraison_create_without_unit(self):
        """Test valid creation without unit (will inherit from PDL)."""
        pdl_id = uuid4()
        livraison = LivraisonCreate(
            pdl_id=pdl_id,
            date_livraison=date(2025, 1, 15),
            quantite_livree=1000.0,
            cout=1250.50,
        )
        assert livraison.pdl_id == pdl_id
        assert livraison.unit is None
        assert livraison.stock_avant_livraison is None

    def test_valid_livraison_create_without_stock(self):
        """Test valid creation without stock_avant_livraison."""
        pdl_id = uuid4()
        livraison = LivraisonCreate(
            pdl_id=pdl_id,
            date_livraison=date(2025, 1, 15),
            quantite_livree=500.0,
            unit=EnergyStorageUnitEnum.kg,
            cout=875.00,
        )
        assert livraison.stock_avant_livraison is None

    def test_valid_livraison_create_without_cost(self):
        """Test valid creation without cost (optional field)."""
        livraison = LivraisonCreate(
            pdl_id=uuid4(),
            date_livraison=date(2025, 1, 15),
            quantite_livree=1000.0,
            unit=EnergyStorageUnitEnum.litre,
        )
        assert livraison.cout is None

    def test_invalid_quantity_zero(self):
        """Test that zero quantity is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonCreate(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 15),
                quantite_livree=0.0,
                cout=1000.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_quantity_negative(self):
        """Test that negative quantity is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonCreate(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 15),
                quantite_livree=-100.0,
                cout=1000.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_cost_zero(self):
        """Test that zero cost is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonCreate(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 15),
                quantite_livree=1000.0,
                cout=0.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_cost_negative(self):
        """Test that negative cost is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonCreate(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 15),
                quantite_livree=1000.0,
                cout=-50.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_stock_negative(self):
        """Test that negative stock is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonCreate(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 15),
                quantite_livree=1000.0,
                cout=1000.0,
                stock_avant_livraison=-100.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_valid_stock_zero(self):
        """Test that zero stock is accepted (tank empty)."""
        pdl_id = uuid4()
        livraison = LivraisonCreate(
            pdl_id=pdl_id,
            date_livraison=date(2025, 1, 15),
            quantite_livree=1000.0,
            cout=1000.0,
            stock_avant_livraison=0.0,
        )
        assert livraison.stock_avant_livraison == 0.0

    def test_all_unit_types_valid(self):
        """Test all unit types are accepted."""
        pdl_id = uuid4()
        for unit in EnergyStorageUnitEnum:
            livraison = LivraisonCreate(
                pdl_id=pdl_id,
                date_livraison=date(2025, 1, 15),
                quantite_livree=100.0,
                unit=unit,
                cout=500.0,
            )
            assert livraison.unit == unit


class TestLivraisonUpdate:
    """Tests for LivraisonUpdate schema (PATCH - partial updates)."""

    def test_all_fields_optional(self):
        """Test that all fields are optional for partial update."""
        update = LivraisonUpdate()
        assert update.date_livraison is None
        assert update.quantite_livree is None
        assert update.unit is None
        assert update.cout is None
        assert update.stock_avant_livraison is None

    def test_update_single_field(self):
        """Test updating only one field."""
        update = LivraisonUpdate(quantite_livree=1500.0)
        assert update.quantite_livree == 1500.0
        assert update.cout is None
        assert update.date_livraison is None

    def test_update_multiple_fields(self):
        """Test updating multiple fields."""
        update = LivraisonUpdate(
            quantite_livree=1500.0,
            cout=1875.00,
        )
        assert update.quantite_livree == 1500.0
        assert update.cout == 1875.00
        assert update.date_livraison is None

    def test_update_all_fields(self):
        """Test updating all fields."""
        update = LivraisonUpdate(
            date_livraison=date(2025, 2, 1),
            quantite_livree=1500.0,
            unit=EnergyStorageUnitEnum.kwh,
            cout=1875.00,
            stock_avant_livraison=300.0,
        )
        assert update.date_livraison == date(2025, 2, 1)
        assert update.quantite_livree == 1500.0
        assert update.unit == EnergyStorageUnitEnum.kwh
        assert update.cout == 1875.00
        assert update.stock_avant_livraison == 300.0

    def test_invalid_quantity_if_provided(self):
        """Test that quantity must be positive if provided."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonUpdate(quantite_livree=0.0)
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_cost_if_provided(self):
        """Test that cost must be positive if provided."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonUpdate(cout=-100.0)
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)

    def test_invalid_stock_if_provided(self):
        """Test that stock must be non-negative if provided."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonUpdate(stock_avant_livraison=-50.0)
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)


class TestLivraisonReplace:
    """Tests for LivraisonReplace schema (PUT - full replacement)."""

    def test_valid_replace_all_fields(self):
        """Test valid replacement with all required fields."""
        pdl_id = uuid4()
        replace = LivraisonReplace(
            pdl_id=pdl_id,
            date_livraison=date(2025, 1, 20),
            quantite_livree=1200.0,
            unit=EnergyStorageUnitEnum.litre,
            cout=1500.00,
            stock_avant_livraison=150.0,
        )
        assert replace.pdl_id == pdl_id
        assert replace.date_livraison == date(2025, 1, 20)
        assert replace.quantite_livree == 1200.0
        assert replace.unit == EnergyStorageUnitEnum.litre
        assert replace.cout == 1500.00
        assert replace.stock_avant_livraison == 150.0

    def test_valid_replace_without_cost(self):
        """Test valid replacement without cost (clears the stored value)."""
        replace = LivraisonReplace(
            pdl_id=uuid4(),
            date_livraison=date(2025, 1, 20),
            quantite_livree=1200.0,
            unit=EnergyStorageUnitEnum.litre,
        )
        assert replace.cout is None

    def test_missing_pdl_id_fails(self):
        """Test that missing pdl_id raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonReplace(
                date_livraison=date(2025, 1, 20),
                quantite_livree=1200.0,
                unit=EnergyStorageUnitEnum.litre,
                cout=1500.00,
            )
        errors = exc_info.value.errors()
        # Check that pdlId is in the error location (uses camelCase alias)
        assert any(err.get("loc") and "pdlId" in str(err.get("loc")) for err in errors)

    def test_missing_unit_fails(self):
        """Test that missing unit raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonReplace(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 20),
                quantite_livree=1200.0,
                cout=1500.00,
            )
        errors = exc_info.value.errors()
        assert any("unit" in str(err) for err in errors)

    def test_invalid_quantity(self):
        """Test that invalid quantity raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonReplace(
                pdl_id=uuid4(),
                date_livraison=date(2025, 1, 20),
                quantite_livree=-100.0,
                unit=EnergyStorageUnitEnum.litre,
                cout=1500.00,
            )
        errors = exc_info.value.errors()
        assert any("greater than 0" in str(err) for err in errors)


class TestLivraisonResponse:
    """Tests for LivraisonResponse schema."""

    def test_from_attributes_valid(self):
        """Test from_attributes with valid model-like object."""

        class MockLivraison:
            id = uuid4()
            pdl_id = uuid4()
            date_livraison = date(2025, 1, 15)
            quantite_livree = 1000.0
            unit = "litre"
            cout = 1250.50
            stock_avant_livraison = 200.0
            source = "manuelle"
            saisie_user_id = uuid4()
            saisie_user_name = "Jean Dupont"
            saisie_at = datetime.now(UTC)
            created_at = datetime.now(UTC)
            updated_at = datetime.now(UTC)

        mock = MockLivraison()
        response = LivraisonResponse.model_validate(mock, from_attributes=True)

        assert response.id == mock.id
        assert response.pdl_id == mock.pdl_id
        assert response.date_livraison == mock.date_livraison
        assert response.quantite_livree == mock.quantite_livree
        assert response.unit == mock.unit
        assert response.cout == mock.cout
        assert response.stock_avant_livraison == mock.stock_avant_livraison
        assert response.source == LivraisonSourceEnum.manuelle
        assert response.saisie_user_id == mock.saisie_user_id
        assert response.saisie_user_name == mock.saisie_user_name
        assert response.saisie_at == mock.saisie_at

    def test_from_dict_valid(self):
        """Test creating response from dict."""
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "date_livraison": date(2025, 1, 15),
            "quantite_livree": 1000.0,
            "unit": "litre",
            "cout": 1250.50,
            "stock_avant_livraison": 200.0,
            "source": "manuelle",
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        response = LivraisonResponse.model_validate(data)

        assert response.id == data["id"]
        assert response.pdl_id == data["pdl_id"]
        # saisie_* fields default to None when absent (legacy rows)
        assert response.saisie_user_id is None
        assert response.saisie_user_name is None
        assert response.saisie_at is None

    def test_response_without_stock(self):
        """Test response when stock is None."""
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "date_livraison": date(2025, 1, 15),
            "quantite_livree": 1000.0,
            "unit": "litre",
            "cout": 1250.50,
            "stock_avant_livraison": None,
            "source": "manuelle",
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        response = LivraisonResponse.model_validate(data)
        assert response.stock_avant_livraison is None

    def test_response_without_cost(self):
        """Test response when cost is None."""
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "date_livraison": date(2025, 1, 15),
            "quantite_livree": 1000.0,
            "unit": "litre",
            "cout": None,
            "stock_avant_livraison": None,
            "source": "manuelle",
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        response = LivraisonResponse.model_validate(data)
        assert response.cout is None


class TestLivraisonResponseKwh:
    """quantite_kwh / facteur_kwh on a delivery row: optional, camel case."""

    @staticmethod
    def _data(**overrides):
        now = datetime.now(UTC)
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "date_livraison": date(2025, 1, 15),
            "quantite_livree": 1000.0,
            "unit": "litre",
            "source": LivraisonSourceEnum.manuelle,
            "created_at": now,
            "updated_at": now,
        }
        data.update(overrides)
        return data

    def test_fields_default_to_none(self):
        """GIVEN a response built without conversion fields
        WHEN read
        THEN both are None."""
        response = LivraisonResponse.model_validate(self._data())
        assert response.quantite_kwh is None
        assert response.facteur_kwh is None

    def test_fields_serialize_in_camel_case(self):
        """GIVEN a response with conversion fields
        WHEN dumped by alias
        THEN the keys are quantiteKwh and facteurKwh."""
        response = LivraisonResponse.model_validate(
            self._data(quantite_kwh=9970.0, facteur_kwh=9.97)
        )
        payload = response.model_dump(by_alias=True)
        assert payload["quantiteKwh"] == 9970.0
        assert payload["facteurKwh"] == 9.97


class TestLivraisonMensuelleProrateeKwh:
    """quantite_kwh on a prorated month of deliveries."""

    def test_optional_and_camel_case(self):
        """GIVEN a month with and without a kWh value
        WHEN built and dumped
        THEN the field defaults to None and serializes as quantiteKwh."""
        sans = LivraisonMensuelleProrateeSchema(
            annee=2025, mois=3, quantite=1600.0, nombre_livraisons=2
        )
        avec = LivraisonMensuelleProrateeSchema(
            annee=2025,
            mois=3,
            quantite=1600.0,
            quantite_kwh=15952.0,
            nombre_livraisons=2,
        )
        assert sans.quantite_kwh is None
        assert avec.model_dump(by_alias=True)["quantiteKwh"] == 15952.0
