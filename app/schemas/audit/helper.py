"""
Helper functions for audit schemas and data extraction.

Provides utilities for extracting values from SQLAlchemy objects,
capturing changes before/after modifications, and formatting audit descriptions.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy.orm import DeclarativeMeta


def serialize_value(value: Any) -> Any:
    """
    Serialize value for JSON storage (convert Enums, UUIDs, dates, etc. to strings).

    ``Decimal`` (what the ORM returns for ``Numeric`` columns) becomes a float:
    ``json.dumps`` does not handle it and the audit JSONB would be lost.

    Args:
        value: Value to serialize

    Returns:
        JSON-serializable value
    """
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (list, tuple, set)):
        return [serialize_value(v) for v in value]
    return value


def extract_values(
    obj: DeclarativeMeta, manual_values: dict[str, Any] | None = None
) -> dict:
    """
    Extract values from a SQLAlchemy object for audit logging.

    Automatically excludes technical fields (id, created_at, updated_at).
    Automatically excludes geometry fields (position, emprise).
    Supports polymorphic models by traversing the entire inheritance hierarchy.

    Args:
        obj: SQLAlchemy object
        manual_values: Optional dictionary of values to use instead of getattr(obj, key)
                       Useful for relationships or properties that might trigger lazy-loading.

    Returns:
        Dictionary of object values (serialized for JSON)

    Example:
        >>> values = extract_values(batiment)
        >>> values
        {"nom": "École Ferry", "surface": 500, "usage_principal": "enseignement"}
        # id, created_at, updated_at, emprise are excluded
    """
    # Technical and geometry fields to exclude
    exclude = {"id", "created_at", "updated_at", "position", "emprise"}

    values = {}

    # Traverse all mappers in hierarchy (supports polymorphism)
    mapper = obj.__mapper__
    for table in mapper.tables:
        for key in table.columns.keys():
            if key not in exclude and key not in values:
                if manual_values and key in manual_values:
                    value = manual_values[key]
                else:
                    value = getattr(obj, key, None)
                values[key] = serialize_value(value)

    # Add extra manual values not present in columns
    if manual_values:
        for key, value in manual_values.items():
            if key not in values:
                values[key] = serialize_value(value)

    return values


def capture_changes(obj: DeclarativeMeta, data: dict) -> tuple[dict, dict]:
    """
    Capture before/after values for audit logging.

    Compares current object values with new values in data to identify changes.
    Geometry fields (position, emprise) are excluded from audit logs.
    Handles order-independent comparison for simple lists.

    Args:
        obj: SQLAlchemy object to be modified
        data: Dictionary of new values to apply

    Returns:
        Tuple (old_values, new_values) with only modified values

    Example:
        >>> old_values, new_values = capture_changes(batiment, {"nom": "New Name", "surface": 500})
        >>> old_values
        {"nom": "Old Name"}
        >>> new_values
        {"nom": "New Name"}
        # surface not included if identical
        # geometry fields (position, emprise) are excluded
    """
    # Exclude geometry fields from audit logs
    exclude_fields = {"position", "emprise"}

    old_values = {}
    new_values = {}

    for key, new_value in data.items():
        if key in exclude_fields:
            continue

        old_value = getattr(obj, key, None)

        # Order-independent comparison for lists of simple types
        if (
            isinstance(old_value, (list, tuple, set))
            and isinstance(new_value, (list, tuple, set))
            and not any(isinstance(v, dict) for v in list(old_value) + list(new_value))
        ):
            # Compare sorted serialized versions
            old_ser = sorted([str(serialize_value(v)) for v in old_value])
            new_ser = sorted([str(serialize_value(v)) for v in new_value])
            is_changed = old_ser != new_ser
        else:
            is_changed = old_value != new_value

        if is_changed:
            old_values[key] = serialize_value(old_value)
            new_values[key] = serialize_value(new_value)

    return old_values, new_values


def capture_changes_nested(
    obj: DeclarativeMeta, data: dict, nested_fields: dict[str, list[str]]
) -> tuple[dict, dict]:
    """
    Capture before/after values for nested data structures.

    Handles cases where input data has nested objects (e.g., Pydantic models)
    but the database model has flattened fields with prefixes.

    Args:
        obj: SQLAlchemy object to be modified
        data: Dictionary with nested objects
        nested_fields: Mapping of nested field name → list of sub-fields
                      Example: {"essence": ["valeur", "unit", "nombre_vehicules"]}

    Returns:
        Tuple (old_values, new_values) with only modified values

    Example:
        >>> # Database has: essence_valeur, essence_unit, essence_nombre_vehicules
        >>> # Input data has: {"essence": {"valeur": 2000, "unit": "litre", "nombre_vehicules": 10}}
        >>> nested_fields = {"essence": ["valeur", "unit", "nombre_vehicules"]}
        >>> old_values, new_values = capture_changes_nested(conso, data, nested_fields)
        >>> old_values
        {"essence_valeur": 1000}
        >>> new_values
        {"essence_valeur": 2000}
        # Other fields not included if identical
    """
    old_values = {}
    new_values = {}

    for nested_key, sub_fields in nested_fields.items():
        nested_obj = data.get(nested_key)
        if nested_obj is not None:
            for sub_field in sub_fields:
                # Build flattened field name (e.g., "essence_valeur")
                full_key = f"{nested_key}_{sub_field}"

                # Get old and new values; the nested input is a dict when it
                # comes from model_dump(), an object otherwise
                old_value = getattr(obj, full_key, None)
                if isinstance(nested_obj, dict):
                    new_value = nested_obj.get(sub_field)
                else:
                    new_value = getattr(nested_obj, sub_field, None)

                # Only capture if changed
                if old_value != new_value:
                    old_values[full_key] = serialize_value(old_value)
                    new_values[full_key] = serialize_value(new_value)

    return old_values, new_values


def format_audit_description(
    action: str,
    entity_display: tuple[str, str],
    entity_name: str,
    changes: dict | None = None,
) -> str:
    """
    Format a human-readable audit description in French.

    Handles proper French grammar with partitive articles.

    Args:
        action: Action type ("CREATE", "UPDATE", "DELETE")
        entity_display: Tuple (display_name, article_partitif) from ENTITY_DISPLAY_NAMES
        entity_name: Human-readable entity identifier
        changes: Dictionary of changes (for UPDATE actions)

    Returns:
        Formatted French description

    Example:
        >>> format_audit_description("CREATE", ("bâtiment", "du"), "École Ferry")
        "Création du bâtiment 'École Ferry'"
        >>> format_audit_description("UPDATE", ("bâtiment", "du"), "École Ferry", {"surface": (500, 750)})
        "Modification du bâtiment 'École Ferry': surface: 500 → 750"
    """
    display_name, article_partitif = entity_display

    # Build description based on action
    if action == "CREATE":
        return f"Création {article_partitif} {display_name} '{entity_name}'"
    elif action == "DELETE":
        return f"Suppression {article_partitif} {display_name} '{entity_name}'"
    elif action == "UPDATE" and changes:
        changes_str = ", ".join(
            [f"{key}: {old} → {new}" for key, (old, new) in changes.items()]
        )
        return f"Modification {article_partitif} {display_name} '{entity_name}': {changes_str}"
    else:
        return f"Action sur {article_partitif} {display_name} '{entity_name}'"
