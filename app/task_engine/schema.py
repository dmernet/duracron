"""JSON Schema subset validation (spec section 5.16).

Supported keywords: type, properties, required, items, enum, additionalProperties,
minLength, maxLength, minimum, maximum, pattern, nullable, format (ignored),
default/description/title (ignored). Unsupported keywords such as $ref / oneOf /
anyOf / allOf / if-then-else are ignored.
"""
from __future__ import annotations

import re
from typing import Any

_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}
ALLOWED_TYPES = set(_TYPE_CHECKS)

SCHEMA_STRUCTURE_KEYWORDS = {
    "type", "properties", "required", "items", "enum", "additionalProperties",
    "minLength", "maxLength", "minimum", "maximum", "pattern", "nullable",
    "format", "default", "description", "title", "examples",
}


def validate_schema_structure(schema: Any, path: str = "schema") -> list[str]:
    """Light structural validation of a schema object itself."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path}: schema must be an object"]
    if "type" in schema:
        t = schema["type"]
        if isinstance(t, str):
            if t not in ALLOWED_TYPES:
                errors.append(f"{path}.type: unsupported type '{t}'")
        elif isinstance(t, list):
            if not t or any(not isinstance(x, str) or x not in ALLOWED_TYPES for x in t):
                errors.append(f"{path}.type: type array must contain valid type names")
        else:
            errors.append(f"{path}.type: must be a string or array of strings")
    if "properties" in schema:
        props = schema["properties"]
        if not isinstance(props, dict):
            errors.append(f"{path}.properties: must be an object")
        else:
            for k, v in props.items():
                errors.extend(validate_schema_structure(v, f"{path}.properties.{k}"))
    if "required" in schema:
        req = schema["required"]
        if not isinstance(req, list) or any(not isinstance(x, str) for x in req):
            errors.append(f"{path}.required: must be an array of strings")
    if "items" in schema:
        errors.extend(validate_schema_structure(schema["items"], f"{path}.items"))
    if "enum" in schema and not isinstance(schema["enum"], list):
        errors.append(f"{path}.enum: must be an array")
    if "additionalProperties" in schema:
        ap = schema["additionalProperties"]
        if not isinstance(ap, (bool, dict)):
            errors.append(f"{path}.additionalProperties: must be boolean or schema")
        elif isinstance(ap, dict):
            errors.extend(validate_schema_structure(ap, f"{path}.additionalProperties"))
    if "pattern" in schema:
        try:
            re.compile(str(schema["pattern"]))
        except re.error:
            errors.append(f"{path}.pattern: invalid regular expression")
    for num_key in ("minLength", "maxLength", "minimum", "maximum"):
        if num_key in schema and (not isinstance(schema[num_key], (int, float)) or isinstance(schema[num_key], bool)):
            errors.append(f"{path}.{num_key}: must be a number")
    return errors


def validate_schema(schema: Any, value: Any, path: str = "$") -> list[str]:
    """Validate *value* against the supported JSON-Schema subset.

    Returns a list of human readable error strings; empty means valid.
    """
    if schema is None or schema == {} or schema is True:
        return []
    if schema is False:
        return [f"{path}: value is not allowed"]
    if not isinstance(schema, dict):
        return [f"{path}: invalid schema"]

    errors: list[str] = []

    if schema.get("nullable") is True and value is None:
        return []

    if "type" in schema:
        types = schema["type"]
        if isinstance(types, str):
            types = [types]
        if not any(isinstance(t, str) and t in _TYPE_CHECKS and _TYPE_CHECKS[t](value) for t in types):
            if value is not None or "null" not in types:
                errors.append(f"{path}: expected type {'/'.join(str(t) for t in types)}, got {type(value).__name__}")
                return errors

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(_json_equal(value, item) for item in schema["enum"]):
            errors.append(f"{path}: value is not one of the allowed enum values")

    if isinstance(value, str):
        if "minLength" in schema and isinstance(schema["minLength"], int) and len(value) < schema["minLength"]:
            errors.append(f"{path}: string shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and isinstance(schema["maxLength"], int) and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and isinstance(schema["pattern"], str):
            try:
                if re.fullmatch(schema["pattern"], value) is None:
                    errors.append(f"{path}: string does not match pattern {schema['pattern']}")
            except re.error:
                pass

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and isinstance(schema["minimum"], (int, float)) and value < schema["minimum"]:
            errors.append(f"{path}: value {value} is below minimum {schema['minimum']}")
        if "maximum" in schema and isinstance(schema["maximum"], (int, float)) and value > schema["maximum"]:
            errors.append(f"{path}: value {value} is above maximum {schema['maximum']}")

    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for req in schema.get("required", []) or []:
            if isinstance(req, str) and req not in value:
                errors.append(f"{path}.{req}: required property is missing")
        for k, v in value.items():
            if k in props:
                errors.extend(validate_schema(props[k], v, f"{path}.{k}"))
            else:
                ap = schema.get("additionalProperties", True)
                if ap is False:
                    errors.append(f"{path}.{k}: additional property is not allowed")
                elif isinstance(ap, dict):
                    errors.extend(validate_schema(ap, v, f"{path}.{k}"))

    if isinstance(value, list) and "items" in schema:
        item_schema = schema["items"]
        for i, item in enumerate(value):
            errors.extend(validate_schema(item_schema, item, f"{path}[{i}]"))

    return errors


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b
