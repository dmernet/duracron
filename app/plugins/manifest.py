"""Plugin Manifest schema & validation (spec section 8.2)."""
from __future__ import annotations

import re
from typing import Any

from app.core.config import ENGINE_API_VERSION
from app.task_engine.schema import validate_schema_structure

PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
METHOD_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
ENTRYPOINT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
IDEMPOTENCY_VALUES = {"none", "client_key", "execution_id"}


def parse_semver(value: Any) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    m = SEMVER_RE.match(value)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def engine_api_compatible(expr: Any, current: str = ENGINE_API_VERSION) -> bool:
    """Check an engine_api_version expression against the engine API version.

    Supported forms: '*', '1.0', '1.0.0', '^1.0', '^1.0.0', '~1.0', '>=1.0',
    '<2.0.0', and whitespace-separated conjunctions like '>=1.0 <2.0'.
    """
    if not isinstance(expr, str) or not expr.strip():
        return False
    cur = parse_semver(current if current.count(".") == 2 else current + ".0")
    if cur is None:
        return False
    parts = expr.strip().split()
    for part in parts:
        if not _compat_single(part, cur):
            return False
    return True


def _compat_single(token: str, cur: tuple[int, int, int]) -> bool:
    if token == "*":
        return True
    if token.startswith("^"):
        base = _parse_loose(token[1:])
        if base is None:
            return False
        return cur[0] == base[0] and cur >= base
    if token.startswith("~"):
        base = _parse_loose(token[1:])
        if base is None:
            return False
        return cur[0] == base[0] and cur[1] == base[1] and cur >= base
    if token.startswith(">="):
        base = _parse_loose(token[2:])
        return base is not None and cur >= base
    if token.startswith(">"):
        base = _parse_loose(token[1:])
        return base is not None and cur > base
    if token.startswith("<="):
        base = _parse_loose(token[2:])
        return base is not None and cur <= base
    if token.startswith("<"):
        base = _parse_loose(token[1:])
        return base is not None and cur < base
    if token.startswith("="):
        base = _parse_loose(token[1:])
        return base is not None and cur == base
    # bare version -> exact major.minor match (patch optional)
    if token.count(".") == 1:
        m = re.match(r"^(\d+)\.(\d+)$", token)
        if not m:
            return False
        return cur[0] == int(m.group(1)) and cur[1] == int(m.group(2))
    base = _parse_loose(token)
    return base is not None and cur == base


def _parse_loose(text: str) -> tuple[int, int, int] | None:
    if re.match(r"^\d+\.\d+$", text):
        a, b = text.split(".")
        return int(a), int(b), 0
    return parse_semver(text)


def validate_manifest(manifest: Any, current_api_version: str = ENGINE_API_VERSION) -> list[dict]:
    """Validate a parsed manifest.json. Returns list of detail dicts (empty = valid)."""
    errors: list[dict] = []

    def err(field: str, code: str, message: str) -> None:
        errors.append({"node_id": None, "field": field, "code": code, "message": message, "plugin_id": None})

    if not isinstance(manifest, dict):
        return [{"node_id": None, "field": "manifest", "code": "PLUGIN_MANIFEST_INVALID",
                 "message": "manifest.json must contain a JSON object", "plugin_id": None}]

    pid = manifest.get("plugin_id")
    if not isinstance(pid, str) or not PLUGIN_ID_RE.match(pid):
        err("plugin_id", "PLUGIN_MANIFEST_INVALID", "plugin_id is required and must match [A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip():
        err("name", "PLUGIN_MANIFEST_INVALID", "name is required and must be a non-empty string")
    ver = manifest.get("version")
    if parse_semver(ver) is None:
        err("version", "PLUGIN_MANIFEST_INVALID", "version must be a semantic version like 1.0.0")
    if "description" in manifest and manifest["description"] is not None and not isinstance(manifest["description"], str):
        err("description", "PLUGIN_MANIFEST_INVALID", "description must be a string")
    api_ver = manifest.get("engine_api_version")
    if api_ver is None:
        err("engine_api_version", "PLUGIN_MANIFEST_INVALID", "engine_api_version is required")
    elif not engine_api_compatible(api_ver, current_api_version):
        err("engine_api_version", "PLUGIN_MANIFEST_INVALID",
            f"engine_api_version '{api_ver}' is not compatible with engine API {current_api_version}")
    entrypoint = manifest.get("entrypoint", "__init__.py")
    if not isinstance(entrypoint, str) or not entrypoint.strip():
        err("entrypoint", "PLUGIN_MANIFEST_INVALID", "entrypoint must be a non-empty string")
    elif ":" in entrypoint:
        if "/" in entrypoint.split(":", 1)[0]:
            err("entrypoint", "PLUGIN_MANIFEST_INVALID", "entrypoint must be '<file.py>' or '<module>:<attr>'")
    elif not entrypoint.endswith(".py"):
        err("entrypoint", "PLUGIN_MANIFEST_INVALID", "entrypoint must reference a .py file or '<module>:<attr>'")

    revision=manifest.get("manifest_version",1)
    if type(revision) is not int or revision not in (1,2) or "functions" in manifest and revision!=2:
        err("manifest_version","PLUGIN_MANIFEST_INVALID","Function exports require manifest revision 2")
    if revision==2:
        from app.functions.registry import validate_exports
        try:
            validate_exports(manifest,parse_semver)
        except Exception:
            err("functions","PLUGIN_MANIFEST_INVALID","Invalid function declaration")
    methods = manifest.get("methods",[])
    if not isinstance(methods, list) or not methods and not manifest.get("functions"):
        err("methods", "PLUGIN_MANIFEST_INVALID", "methods must be a non-empty array")
        return errors
    seen: set[tuple[str, str]] = set()
    for i, m in enumerate(methods):
        base = f"methods[{i}]"
        if not isinstance(m, dict):
            err(base, "PLUGIN_MANIFEST_INVALID", "method declaration must be an object")
            continue
        mid = m.get("method_id")
        if not isinstance(mid, str) or not METHOD_ID_RE.match(mid):
            err(f"{base}.method_id", "PLUGIN_MANIFEST_INVALID", "method_id is required and must be a valid identifier")
        mver = m.get("version")
        if parse_semver(mver) is None:
            err(f"{base}.version", "PLUGIN_MANIFEST_INVALID", "method version must be a semantic version like 1.0.0")
        if isinstance(mid, str) and isinstance(mver, str):
            if (mid, mver) in seen:
                err(f"{base}.method_id", "PLUGIN_MANIFEST_INVALID", f"duplicate method declaration {mid}@{mver} in manifest")
            seen.add((mid, mver))
        if "name" in m and m["name"] is not None and not isinstance(m["name"], str):
            err(f"{base}.name", "PLUGIN_MANIFEST_INVALID", "method name must be a string")
        ep = m.get("entrypoint")
        if not isinstance(ep, str) or not ENTRYPOINT_RE.match(ep):
            err(f"{base}.entrypoint", "PLUGIN_MANIFEST_INVALID", "entrypoint is required and must look like 'methods.module:function'")
        for sk in ("input_schema", "output_schema"):
            if sk in m and m[sk] is not None:
                if not isinstance(m[sk], dict):
                    err(f"{base}.{sk}", "PLUGIN_MANIFEST_INVALID", f"{sk} must be an object")
                else:
                    for msg in validate_schema_structure(m[sk], f"{base}.{sk}"):
                        err(f"{base}.{sk}", "PLUGIN_MANIFEST_INVALID", msg)
        if "timeout" in m and m["timeout"] is not None:
            if not isinstance(m["timeout"], (int, float)) or isinstance(m["timeout"], bool) or m["timeout"] <= 0:
                err(f"{base}.timeout", "PLUGIN_MANIFEST_INVALID", "timeout must be a positive number")
        if "retry_policy" in m and m["retry_policy"] is not None:
            rp = m["retry_policy"]
            if not isinstance(rp, dict):
                err(f"{base}.retry_policy", "PLUGIN_MANIFEST_INVALID", "retry_policy must be an object")
            else:
                if "max_attempts" in rp and (not isinstance(rp["max_attempts"], int) or isinstance(rp["max_attempts"], bool) or rp["max_attempts"] < 1):
                    err(f"{base}.retry_policy.max_attempts", "PLUGIN_MANIFEST_INVALID", "max_attempts must be an integer >= 1")
                if "delay_seconds" in rp and (not isinstance(rp["delay_seconds"], (int, float)) or isinstance(rp["delay_seconds"], bool) or rp["delay_seconds"] < 0):
                    err(f"{base}.retry_policy.delay_seconds", "PLUGIN_MANIFEST_INVALID", "delay_seconds must be a number >= 0")
        if "idempotency" in m and m["idempotency"] is not None and m["idempotency"] not in IDEMPOTENCY_VALUES:
            err(f"{base}.idempotency", "PLUGIN_MANIFEST_INVALID", "idempotency must be one of none | client_key | execution_id")
        if "side_effect" in m and m["side_effect"] is not None and not isinstance(m["side_effect"], bool):
            err(f"{base}.side_effect", "PLUGIN_MANIFEST_INVALID", "side_effect must be a boolean")
    return errors


def normalize_manifest(manifest: dict) -> dict:
    """Fill defaults so downstream code can rely on every field being present."""
    methods = []
    for m in manifest.get("methods", []):
        methods.append({
            "method_id": m["method_id"],
            "version": m["version"],
            "name": m.get("name") or m["method_id"],
            "description": m.get("description") or "",
            "entrypoint": m["entrypoint"],
            "input_schema": m.get("input_schema") or {},
            "output_schema": m.get("output_schema") or {},
            "timeout": float(m.get("timeout") or 30.0),
            "retry_policy": dict(m.get("retry_policy") or {"max_attempts": 1, "delay_seconds": 0}),
            "idempotency": m.get("idempotency") or "none",
            "side_effect": bool(m.get("side_effect", False)),
        })
    result = {
        "plugin_id": manifest["plugin_id"],
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest.get("description") or "",
        "engine_api_version": manifest["engine_api_version"],
        "entrypoint": manifest.get("entrypoint", "__init__.py"),
        "methods": methods,
    }
    if manifest.get("manifest_version")==2:
        result.update(manifest_version=2,functions=manifest.get("functions",[]))
    if "resources" in manifest:
        result["resources"] = manifest["resources"]
    return result
