"""Helpers for converting dict keys between naming conventions."""

from typing import Any

from pydantic.alias_generators import to_camel


def camelize_dict_keys(value: Any) -> Any:
    """Recursively convert dict keys from snake_case to camelCase.

    Only keys are converted; values are left untouched (enum values such as
    "non_renseigne" are data, not field names). Lists are traversed so that
    nested structures are handled as well.
    """
    if isinstance(value, dict):
        return {to_camel(key): camelize_dict_keys(val) for key, val in value.items()}
    if isinstance(value, list):
        return [camelize_dict_keys(item) for item in value]
    return value
