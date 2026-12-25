"""Controlled $ref resolution and condition expression evaluation.

No Python eval() is used anywhere. References are dot-path lookups against a
read-only context root built by the executor; condition expressions are
interpreted from a fixed operator whitelist (spec sections 5.6 / 5.7).
"""
from __future__ import annotations

import re
from typing import Any, Optional

from app.core.errors import (
    CONTEXT_REF_NOT_FOUND,
    EXPRESSION_INVALID,
    EXPRESSION_TYPE_ERROR,
    EngineError,
)

REF_ROOTS = {"input", "nodes", "loop", "subflow", "parallel", "run"}

BINARY_OPERATORS = {
    "eq", "ne", "gt", "gte", "lt", "lte",
    "in", "not_in", "contains", "starts_with", "ends_with",
}
UNARY_OPERATORS = {"is_null", "not_null"}
LOGICAL_OPERATORS = {"and", "or", "not"}
ALL_OPERATORS = BINARY_OPERATORS | UNARY_OPERATORS | LOGICAL_OPERATORS

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


# ---------------------------------------------------------------------------
# Reference syntax & structure validation
# ---------------------------------------------------------------------------
def validate_ref_path(path: Any) -> Optional[str]:
    """Return an error message when *path* is not a valid reference path."""
    if not isinstance(path, str) or not path:
        return "reference must be a non-empty string"
    if any(ch.isspace() for ch in path):
        return "reference must not contain whitespace"
    parts = path.split(".")
    if any(not p for p in parts):
        return "reference contains an empty path segment"
    if not all(_SEGMENT_RE.match(p) for p in parts):
        return "reference contains an invalid path segment"
    root = parts[0]
    if root not in REF_ROOTS:
        return f"unsupported reference root '{root}'"
    if root == "run" and (len(parts) < 2 or parts[1] not in {"id", "parent_id"}):
        return "run references support only run.id and run.parent_id"
    if root == "loop" and len(parts) < 2:
        return "loop reference is incomplete"
    if root == "nodes" and len(parts) < 2:
        return "nodes reference is incomplete"
    if root == "parallel" and len(parts) < 2:
        return "parallel reference is incomplete"
    return None


def validate_value_refs(value: Any, path: str = "") -> list[tuple[str, str, str]]:
    """Validate the structural rules of nested `$ref` objects.

    Returns a list of (field_path, code, message) tuples.
    """
    errors: list[tuple[str, str, str]] = []
    if isinstance(value, dict):
        if "$ref" in value:
            if len(value) > 1:
                errors.append((path or "$ref", EXPRESSION_INVALID, "a $ref object must contain only the $ref key"))
            err = validate_ref_path(value.get("$ref"))
            if err:
                errors.append((path or "$ref", EXPRESSION_INVALID, err))
            return errors
        for k, v in value.items():
            sub = f"{path}.{k}" if path else str(k)
            errors.extend(validate_value_refs(v, sub))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            errors.extend(validate_value_refs(item, f"{path}[{i}]"))
    return errors


def validate_expression(expr: Any, path: str = "expression") -> list[tuple[str, str, str]]:
    errors: list[tuple[str, str, str]] = []
    if not isinstance(expr, dict):
        return [(path, EXPRESSION_INVALID, "expression must be an object")]
    op = expr.get("operator")
    if not isinstance(op, str) or op not in ALL_OPERATORS:
        return [(f"{path}.operator", EXPRESSION_INVALID, f"unsupported operator '{op}'")]

    allowed_keys = {"operator"}
    if op in BINARY_OPERATORS:
        allowed_keys |= {"left", "right"}
        for key in ("left", "right"):
            if key not in expr:
                errors.append((f"{path}.{key}", EXPRESSION_INVALID, f"operator '{op}' requires '{key}'"))
        for key in ("left", "right"):
            if key in expr:
                errors.extend(validate_value_refs(expr[key], f"{path}.{key}"))
    elif op in UNARY_OPERATORS:
        allowed_keys |= {"left"}
        if "left" not in expr:
            errors.append((f"{path}.left", EXPRESSION_INVALID, f"operator '{op}' requires 'left'"))
        else:
            errors.extend(validate_value_refs(expr["left"], f"{path}.left"))
    elif op == "not":
        allowed_keys |= {"operand"}
        if "operand" not in expr:
            errors.append((f"{path}.operand", EXPRESSION_INVALID, "operator 'not' requires 'operand'"))
        else:
            errors.extend(validate_expression(expr["operand"], f"{path}.operand"))
    elif op in {"and", "or"}:
        allowed_keys |= {"operands"}
        operands = expr.get("operands")
        if not isinstance(operands, list) or not operands:
            errors.append((f"{path}.operands", EXPRESSION_INVALID, f"operator '{op}' requires a non-empty 'operands' array"))
        else:
            for i, sub in enumerate(operands):
                errors.extend(validate_expression(sub, f"{path}.operands[{i}]"))

    extra = set(expr.keys()) - allowed_keys
    for key in sorted(extra):
        errors.append((f"{path}.{key}", EXPRESSION_INVALID, f"unexpected key '{key}' for operator '{op}'"))
    return errors


def validate_case_expression(config: dict) -> list[tuple[str, str, str]]:
    """Validate a condition.case config. Returns (field, code, message)."""
    errors: list[tuple[str, str, str]] = []
    if "expression" not in config:
        errors.append(("config.expression", EXPRESSION_INVALID, "CASE requires 'expression'"))
    else:
        errors.extend(validate_value_refs(config["expression"], "config.expression"))
    cases = config.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append(("config.cases", EXPRESSION_INVALID, "CASE requires a non-empty 'cases' array"))
        return errors
    seen: set[str] = set()
    for i, case in enumerate(cases):
        base = f"config.cases[{i}]"
        if not isinstance(case, dict):
            errors.append((base, EXPRESSION_INVALID, "case must be an object"))
            continue
        for key in case:
            if key not in {"case_id", "operator", "value"}:
                errors.append((f"{base}.{key}", EXPRESSION_INVALID, f"unexpected key '{key}' in case"))
        cid = case.get("case_id")
        if not isinstance(cid, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", cid) or cid == "default":
            errors.append((f"{base}.case_id", EXPRESSION_INVALID, "case_id must match [A-Za-z_][A-Za-z0-9_-]* and must not be 'default'"))
        elif cid in seen:
            errors.append((f"{base}.case_id", EXPRESSION_INVALID, f"duplicate case_id '{cid}'"))
        else:
            seen.add(cid)
        op = case.get("operator")
        if not isinstance(op, str) or op not in BINARY_OPERATORS:
            errors.append((f"{base}.operator", EXPRESSION_INVALID, f"unsupported case operator '{op}'"))
        if "value" not in case:
            errors.append((f"{base}.value", EXPRESSION_INVALID, "case requires 'value'"))
        else:
            errors.extend(validate_value_refs(case["value"], f"{base}.value"))
    return errors


# ---------------------------------------------------------------------------
# Runtime resolution
# ---------------------------------------------------------------------------
def resolve_ref(path: str, root: dict) -> Any:
    parts = path.split(".")
    cur: Any = root
    walked = parts[0]
    for idx, seg in enumerate(parts):
        if idx > 0:
            walked = f"{walked}.{seg}"
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.lstrip("-").isdigit() and 0 <= int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            raise EngineError(
                CONTEXT_REF_NOT_FOUND,
                f"context reference not found: {path}",
                [{"ref": path, "missing": walked}],
            )
    return cur


def resolve_value(value: Any, root: dict) -> Any:
    """Recursively resolve `$ref` objects embedded in objects / arrays."""
    if isinstance(value,str) and "${" in value and "_dc1" in root:
        return root["_dc1"].render(value,root)
    if isinstance(value, dict):
        if "_dc1" in root and ("$secret" in value or "$artifact" in value):
            return value.copy()
        if "$ref" in value:
            if len(value) > 1:
                raise EngineError(EXPRESSION_INVALID, "a $ref object must contain only the $ref key")
            return resolve_ref(value["$ref"], root)
        result, misses = {}, None
        for k, v in value.items():
            try:
                result[k] = resolve_value(v, root)
            except Exception as exc:
                from app.functions.registry import NeedValue, collect_needs
                if not isinstance(exc, NeedValue):
                    raise
                misses = exc if misses is None else collect_needs(misses, exc)
                result[k] = None
        if misses is not None:
            raise misses
        return result
    if isinstance(value, list):
        result, misses = [], None
        for v in value:
            try:
                result.append(resolve_value(v, root))
            except Exception as exc:
                from app.functions.registry import NeedValue, collect_needs
                if not isinstance(exc, NeedValue):
                    raise
                misses = exc if misses is None else collect_needs(misses, exc)
                result.append(None)
        if misses is not None:
            raise misses
        return result
    return value


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------
def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_error(op: str, left: Any, right: Any) -> EngineError:
    return EngineError(
        EXPRESSION_TYPE_ERROR,
        f"type mismatch for operator '{op}': {type(left).__name__} vs {type(right).__name__}",
        [{"operator": op, "left_type": type(left).__name__, "right_type": type(right).__name__}],
    )


def _strict_equal(a: Any, b: Any, *, raise_on_mismatch: bool = True, op: str = "eq") -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a == b
        if raise_on_mismatch:
            raise _type_error(op, a, b)
        return False
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        for x, y in zip(a, b):
            if not _strict_equal(x, y, raise_on_mismatch=raise_on_mismatch, op=op):
                return False
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a.keys()) != set(b.keys()):
            return False
        for k in a:
            if not _strict_equal(a[k], b[k], raise_on_mismatch=raise_on_mismatch, op=op):
                return False
        return True
    if raise_on_mismatch:
        raise _type_error(op, a, b)
    return False


def apply_binary(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return _strict_equal(left, right, raise_on_mismatch=True, op=op)
    if op == "ne":
        return not _strict_equal(left, right, raise_on_mismatch=True, op=op)
    if op in {"gt", "gte", "lt", "lte"}:
        if _is_number(left) and _is_number(right):
            pass
        elif isinstance(left, str) and isinstance(right, str):
            pass
        else:
            raise _type_error(op, left, right)
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        return left <= right
    if op in {"in", "not_in"}:
        if not isinstance(right, list):
            raise EngineError(
                EXPRESSION_TYPE_ERROR,
                f"operator '{op}' requires the right operand to be an array",
                [{"operator": op, "right_type": type(right).__name__}],
            )
        found = any(_strict_equal(left, item, raise_on_mismatch=False, op=op) for item in right)
        return found if op == "in" else not found
    if op == "contains":
        if isinstance(left, str):
            if not isinstance(right, str):
                raise _type_error(op, left, right)
            return right in left
        if isinstance(left, list):
            return any(_strict_equal(item, right, raise_on_mismatch=False, op=op) for item in left)
        if isinstance(left, dict):
            if not isinstance(right, str):
                raise _type_error(op, left, right)
            return right in left
        raise _type_error(op, left, right)
    if op in {"starts_with", "ends_with"}:
        if not (isinstance(left, str) and isinstance(right, str)):
            raise _type_error(op, left, right)
        return left.startswith(right) if op == "starts_with" else left.endswith(right)
    raise EngineError(EXPRESSION_INVALID, f"unsupported operator '{op}'")


def evaluate_expression(expr: Any, root: dict) -> bool:
    """Evaluate a condition expression to a boolean."""
    if isinstance(expr,str) and "_dc1" in root:
        from app.functions.language import boolean
        return boolean(resolve_value(expr,root))
    if not isinstance(expr, dict):
        raise EngineError(EXPRESSION_INVALID, "expression must be an object")
    op = expr.get("operator")
    if not isinstance(op, str) or op not in ALL_OPERATORS:
        raise EngineError(EXPRESSION_INVALID, f"unsupported operator '{op}'")

    if op in BINARY_OPERATORS:
        if "left" not in expr or "right" not in expr:
            raise EngineError(EXPRESSION_INVALID, f"operator '{op}' requires 'left' and 'right'")
        left = resolve_value(expr["left"], root)
        right = resolve_value(expr["right"], root)
        return apply_binary(op, left, right)

    if op in UNARY_OPERATORS:
        if "left" not in expr:
            raise EngineError(EXPRESSION_INVALID, f"operator '{op}' requires 'left'")
        val = resolve_value(expr["left"], root)
        return (val is None) if op == "is_null" else (val is not None)

    if op == "not":
        if "operand" not in expr:
            raise EngineError(EXPRESSION_INVALID, "operator 'not' requires 'operand'")
        val = evaluate_expression(expr["operand"], root)
        return not val

    # and / or
    operands = expr.get("operands")
    if not isinstance(operands, list) or not operands:
        raise EngineError(EXPRESSION_INVALID, f"operator '{op}' requires a non-empty 'operands' array")
    if op == "and":
        for sub in operands:
            if not evaluate_expression(sub, root):
                return False
        return True
    for sub in operands:
        if evaluate_expression(sub, root):
            return True
    return False


def evaluate_case(config: dict, root: dict) -> str:
    """Return the matched case_id or 'default'."""
    if "expression" not in config and "_dc1" in root:
        return next((c["case_id"] for c in config["cases"] if evaluate_expression(c["condition"],root)),"default")
    subject = resolve_value(config.get("expression"), root)
    for case in config.get("cases", []):
        op = case.get("operator")
        if not isinstance(op, str) or op not in BINARY_OPERATORS:
            raise EngineError(EXPRESSION_INVALID, f"unsupported case operator '{op}'")
        value = resolve_value(case.get("value"), root)
        if apply_binary(op, subject, value):
            return case["case_id"]
    return "default"
