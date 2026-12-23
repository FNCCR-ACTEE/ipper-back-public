from decimal import Decimal
import json
from unittest.mock import MagicMock
from uuid import uuid4

from app.constants.audit import ENTITY_CONSOMMATION_VEHICULE, ENTITY_NESTED_FIELDS
from app.models.consommation_eclairage_public import ConsommationEclairagePublic
from app.models.consommation_vehicule import ConsommationVehicule
from app.schemas.audit.helper import (
    capture_changes,
    capture_changes_nested,
    extract_values,
    serialize_value,
)


def _conso_with_decimal() -> ConsommationEclairagePublic:
    """Transient instance (no session) of the only model with a Numeric column:
    the ORM hands such columns back as Decimal."""
    return ConsommationEclairagePublic(
        id=uuid4(),
        op_id="219400801",
        annee=2024,
        nombre_points_lumineux=10,
        donnee_points_lumineux=Decimal("1234.56"),
    )


def test_serialize_value():
    assert serialize_value("test") == "test"
    assert serialize_value(1) == 1
    uid = uuid4()
    assert serialize_value(uid) == str(uid)
    assert serialize_value(["a", "b"]) == ["a", "b"]


def test_serialize_value_converts_decimal_to_float():
    """GIVEN a Decimal (what the ORM returns for a Numeric column), bare or nested
    WHEN it is serialized for the audit JSONB
    THEN it becomes a float that json.dumps accepts."""
    assert serialize_value(Decimal("1234.56")) == 1234.56
    assert isinstance(serialize_value(Decimal("0")), float)
    assert serialize_value([Decimal("1.5"), Decimal("2")]) == [1.5, 2.0]
    json.dumps(serialize_value({"a": 1}))
    json.dumps(serialize_value(Decimal("99.99")))


def test_extract_values_on_real_model_with_numeric_column_is_json_serializable():
    """GIVEN a real ConsommationEclairagePublic whose Numeric column holds a Decimal
    WHEN its values are extracted for a DELETE/CREATE audit entry
    THEN the snapshot is JSON serializable and the amount is stored as a number
    (the delete_one tests mock extract_values and cannot catch this)."""
    conso = _conso_with_decimal()

    values = extract_values(conso)

    json.dumps(values)
    assert values["donnee_points_lumineux"] == 1234.56
    assert isinstance(values["donnee_points_lumineux"], float)
    assert values["nombre_points_lumineux"] == 10
    assert values["annee"] == 2024
    assert "id" not in values


def test_capture_changes_with_decimal_attribute_is_json_serializable():
    """GIVEN a real model holding a Decimal and an UPDATE payload with a float
    WHEN the before/after values are captured
    THEN both sides are JSON serializable and the old Decimal is a float."""
    conso = _conso_with_decimal()

    old_values, new_values = capture_changes(
        conso, {"donnee_points_lumineux": 99.99, "nombre_points_lumineux": 10}
    )

    json.dumps(old_values)
    json.dumps(new_values)
    assert old_values == {"donnee_points_lumineux": 1234.56}
    assert new_values == {"donnee_points_lumineux": 99.99}


def test_extract_values_with_manual():
    obj = MagicMock()
    obj.nom = "Test"
    obj.id = uuid4()

    # Mock mapper to simulate columns
    mapper = MagicMock()
    table = MagicMock()
    table.columns.keys.return_value = ["nom", "id"]
    mapper.tables = [table]
    obj.__mapper__ = mapper

    res = extract_values(obj, manual_values={"parcelles": ["P1", "P2"]})
    assert res["nom"] == "Test"
    assert "id" not in res
    assert res["parcelles"] == ["P1", "P2"]


def test_capture_changes_lists():
    obj = MagicMock()
    obj.parcelles = ["P1", "P2"]

    # Same elements, different order -> No change
    old_vals, new_values = capture_changes(obj, {"parcelles": ["P2", "P1"]})
    assert old_vals == {}
    assert new_values == {}

    # Different elements -> Change
    old_vals, new_values = capture_changes(obj, {"parcelles": ["P2", "P3"]})
    assert old_vals["parcelles"] == ["P1", "P2"]
    assert new_values["parcelles"] == ["P2", "P3"]


def test_capture_changes_nested_reads_dumped_energies():
    # GIVEN a stored essence of 5234 L for 152 vehicles
    conso = ConsommationVehicule(
        essence_valeur=5234.0, essence_unit="litre", essence_nombre_vehicules=152
    )

    # WHEN the update arrives as model_dump() output (nested dicts)
    old_values, new_values = capture_changes_nested(
        conso,
        {"essence": {"valeur": 5734.0, "unit": "litre", "nombre_vehicules": 152}},
        ENTITY_NESTED_FIELDS[ENTITY_CONSOMMATION_VEHICULE],
    )

    # THEN only the changed value is captured, with its new value
    assert old_values == {"essence_valeur": 5234.0}
    assert new_values == {"essence_valeur": 5734.0}
