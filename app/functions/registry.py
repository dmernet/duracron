"""Function descriptors, exact-version binding and out-of-transaction invocation."""

import json
import re
from contextvars import ContextVar
from functools import wraps

from sqlalchemy import text
from app.dependencies import split_method_id

from app.core.errors import EngineError
from app.task_engine.schema import validate_schema_structure, validate_schema
from .builtin import NAMES, SIGNATURES, accepts, require
from .language import parts, ROOTS

RESERVED = {n.split(".")[0] for n in NAMES} | ROOTS | {"core", "regex", "now"}
CACHE = ContextVar("function_results", default=None)
REPLAY_VALUES = ContextVar("replay_values", default=None)


def frozen_value(key, factory):
    """Keep identity and clock values stable while resolving pure function misses."""
    values = REPLAY_VALUES.get()
    if values is None:
        return factory()
    if key not in values:
        values[key] = factory()
    return values[key]


class NeedValue(Exception):
    """Signals a pure Function call that must be evaluated outside the transaction."""

    def __init__(self, key, binding, args, *, cancelled=None, remaining=None):
        self.key, self.binding, self.args_json = key, binding, args
        self.cancelled = cancelled
        self.remaining_budget = remaining
        self.entries = [(key, binding, args, remaining)]

    def merge(self, other):
        seen = {entry[0] for entry in self.entries}
        for entry in other.entries:
            if entry[0] not in seen:
                seen.add(entry[0])
                self.entries.append(entry)
        if self.cancelled is None:
            self.cancelled = other.cancelled
        if other.remaining_budget is not None and (
            self.remaining_budget is None or other.remaining_budget < self.remaining_budget
        ):
            self.remaining_budget = other.remaining_budget


def collect_needs(first, other):
    first.merge(other)
    return first


def resolve(binding, args, *, cancelled=None, remaining=None):
    if cancelled is not None and cancelled():
        raise EngineError("RUN_CANCELLED", "Expression evaluation cancelled")
    if remaining is not None and remaining < 0:
        raise EngineError("EXPRESSION_LIMIT_EXCEEDED", "Expression budget exhausted")
    cache = CACHE.get()
    require(cache is not None, "FUNCTION_DISABLED")
    key = (binding["function_id"], binding["version"], binding.get("provider_id"),
           binding.get("provider_version"), json.dumps(args, allow_nan=False))
    if key not in cache:
        require(len(cache) < 128, "EXPRESSION_LIMIT_EXCEEDED")
        raise NeedValue(key, binding, args, cancelled=cancelled, remaining=remaining)
    if isinstance(cache[key], EngineError):
        raise cache[key]
    return json.loads(cache[key])


def outside_transaction(fn):
    """On a cache miss unwind the transaction, compute the pure values and revalidate the transition."""

    @wraps(fn)
    def wrapper(self, *args, **kwargs):
        if CACHE.get() is not None:
            return fn(self, *args, **kwargs)
        cache = {}
        token = CACHE.set(cache)
        replay_token = REPLAY_VALUES.set({})
        try:
            while True:
                try:
                    return fn(self, *args, **kwargs)
                except NeedValue as need:
                    from app.methods.base import MethodCancelled
                    from app.plugins.backend import FunctionCall

                    if need.cancelled is not None and need.cancelled():
                        raise EngineError("RUN_CANCELLED", "Expression evaluation cancelled")
                    for key, binding, call_args, remaining in need.entries:
                        if key in cache:
                            continue
                        if need.cancelled is not None and need.cancelled():
                            raise EngineError("RUN_CANCELLED", "Expression evaluation cancelled")
                        try:
                            backend = self.registry._plugin_provider.backend
                            value = backend.evaluate_function(
                                FunctionCall(
                                    binding=binding,
                                    args=tuple(call_args),
                                    metadata={"expression_language": "dc1"},
                                    cancelled=need.cancelled,
                                    remaining_budget=remaining,
                                )
                            )
                            result = json.dumps(value, allow_nan=False)
                            require(len(result.encode()) <= 1048576, "FUNCTION_OUTPUT_INVALID")
                            cache[key] = result
                        except MethodCancelled:
                            raise EngineError("RUN_CANCELLED", "Expression evaluation cancelled")
                        except EngineError as exc:
                            if exc.code in ("EXPRESSION_LIMIT_EXCEEDED", "RUN_CANCELLED"):
                                raise
                            cache[key] = EngineError("FUNCTION_OUTPUT_INVALID", "Function evaluation failed")
                        except Exception:
                            cache[key] = EngineError("FUNCTION_OUTPUT_INVALID", "Function evaluation failed")
        finally:
            CACHE.reset(token)
            REPLAY_VALUES.reset(replay_token)

    return wrapper


def validate_exports(manifest, semver):
    entries = manifest.get("functions", [])
    require(isinstance(entries, list))
    seen = set()
    for f in entries:
        fid = f["function_id"]
        require(
            re.fullmatch(r"[A-Za-z_]\w*\.[A-Za-z_]\w*", fid, re.ASCII) and fid.split(".")[0] not in RESERVED
        )
        require(semver(f["version"]) and (fid, f["version"]) not in seen)
        seen.add((fid, f["version"]))
        require(re.fullmatch(r"\w+(?:\.\w+)*:\w+", f["entrypoint"]))
        require(not missing_fields(f))
        require("missing_fields" not in f and "descriptor_complete" not in f)


def missing_fields(f):
    """Independent field diagnostics for installed and incoming manifests."""
    missing = []
    for key in ("parameters", "return_schema", "errors", "examples"):
        try:
            value = f[key]
            if key == "parameters":
                require(isinstance(value, list))
                names = set()
                optional = False
                for p in value:
                    name = p["name"]
                    require(isinstance(name, str) and name.strip() and name not in names)
                    names.add(name)
                    require(not validate_schema_structure(p["schema"]))
                    if "default" in p:
                        optional = True
                        require(not validate_schema(p["schema"], p["default"]))
                    else:
                        require(not optional)
            elif key == "return_schema":
                require(not validate_schema_structure(value))
            elif key == "errors":
                require(isinstance(value, list) and all(isinstance(e, str) and e.strip() for e in value))
                require(len(value) == len(set(value)))
            else:
                require(isinstance(value, list) and value)
                for ex in value:
                    require(isinstance(ex, dict) and isinstance(ex["args"], list) and "result" in ex)
                    if "parameters" not in missing:
                        arguments(f, ex["args"])
                    if "return_schema" not in missing:
                        require(not validate_schema(f["return_schema"], ex["result"]))
        except (KeyError, TypeError, ValueError, EngineError, IndexError, AttributeError):
            missing.append(key)
    return missing


def discovery(row):
    missing = [] if row["provider_type"] == "builtin" else missing_fields(row)
    return dict(row, descriptor_complete=not missing, missing_fields=missing)


def arguments(f, args):
    params = f["parameters"]
    require(isinstance(args, list) and len(args) <= len(params))
    result = []
    for i, p in enumerate(params):
        require(i < len(args) or "default" in p)
        value = args[i] if i < len(args) else p["default"]
        require(not validate_schema(p["schema"], value))
        result.append(value)
    return result


def _plugin_rows(conn, providers=None):
    base = "SELECT plugin_id,version,status,manifest_json FROM plugin_versions"
    if providers is None:
        return conn.execute(text(base + " ORDER BY plugin_id,version")).mappings()
    pairs = sorted(set(providers))
    rows = []
    for start in range(0, len(pairs), 200):
        chunk = pairs[start:start + 200]
        clauses = " OR ".join(
            f"(plugin_id=:pid{i} AND version=:ver{i})" for i in range(len(chunk))
        )
        params = {}
        for i, (pid, ver) in enumerate(chunk):
            params[f"pid{i}"], params[f"ver{i}"] = pid, ver
        rows.extend(conn.execute(text(f"{base} WHERE {clauses} ORDER BY plugin_id,version"), params).mappings())
    return rows


def catalog(conn, providers=None):
    from .descriptors import BUILTINS
    for name in sorted(NAMES):
        yield dict(
            function_id=name,
            **BUILTINS[name],
            signature=name + "(" + ", ".join(SIGNATURES[name]) + ")",
            version="1.0.0",
            provider_id="core",
            provider_type="builtin",
            provider_version="1.0.0",
            status="available",
        )
    for r in _plugin_rows(conn, providers):
        for f in json.loads(r["manifest_json"]).get("functions", []):
            yield dict(
                {k: v for k, v in f.items() if k != "entrypoint"},
                provider_id=r["plugin_id"],
                provider_type="plugin",
                provider_version=r["version"],
                status="available" if r["status"] == "enabled" else "disabled",
            )


def calls(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from calls(v)
    elif isinstance(value, list):
        for v in value:
            yield from calls(v)
    elif isinstance(value, str) and "${" in value:
        stack = list(parts(value))
        while stack:
            node = stack.pop()
            if isinstance(node, tuple):
                if node[0] == "call":
                    yield node[1], len(node[2])
                elif node[0] == "receiver":
                    matches = [
                        f for f in ("array." + node[1], "date." + node[1], "string." + node[1]) if f in NAMES
                    ]
                    require(len(matches) == 1, "FUNCTION_AMBIGUOUS")
                    yield matches[0], len(node[2])
                stack.extend(node[1:])
            elif isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                stack.extend(node.values())


def bind(conn, raw):
    settings = raw.get("settings") or {}
    if not settings.get("expression_language"):
        return []
    pins = settings.get("function_versions", {})
    require(isinstance(pins, dict))
    rows = list(catalog(conn))
    refs = {}
    for fid, n in calls(raw["nodes"]):
        matches = [
            f
            for f in rows
            if f["function_id"] == fid
            and f["status"] == "available"
            and (fid not in pins or pins[fid] == f["version"])
        ]
        if len(matches) != 1:
            raise EngineError("FUNCTION_NOT_FOUND", "Missing or ambiguous function", http_status=422)
        f = matches[0]
        if fid in NAMES:
            require(accepts(fid, n), "FUNCTION_ARGUMENT_INVALID")
        elif "parameters" in f:
            require(sum("default" not in p for p in f["parameters"]) <= n <= len(f["parameters"]))
        refs[fid] = f
    require(pins.keys() <= refs.keys(), "FUNCTION_NOT_FOUND")
    return list(refs.values())


def snapshot(conn, task_id, version):
    rows = (
        conn.execute(
            text("""SELECT d.* FROM task_version_dependencies d JOIN task_versions t ON
      t.id=d.task_version_id WHERE t.task_id=:id AND t.version=:v AND d.method_id LIKE '@fn:%'"""),
            {"id": task_id, "v": version},
        )
        .mappings()
        .all()
    )
    if not rows:
        return []
    requested = {}
    for r in rows:
        if r["provider_type"] == "plugin":
            requested.setdefault((r["provider_id"], r["provider_version"]), set()).add(
                (split_method_id(r["method_id"])[1], r["method_version"])
            )
    available = {
        (f["function_id"], f["version"], f["provider_id"], f["provider_version"])
        for f in catalog(conn, providers=requested.keys() if requested else [])
        if f["status"] == "available"
    }
    result = []
    for r in rows:
        _, fid = split_method_id(r["method_id"])
        if (fid, r["method_version"], r["provider_id"], r["provider_version"]) not in available:
            raise EngineError("FUNCTION_DISABLED", "Pinned function unavailable", http_status=409)
        result.append(
            dict(
                function_id=fid,
                version=r["method_version"],
                provider_type=r["provider_type"],
                provider_id=r["provider_id"],
                provider_version=r["provider_version"],
            )
        )
    return result


def published_functions(conn, task_id, version):
    rows = conn.execute(
        text("""
        SELECT d.method_id, d.method_version, d.provider_id, d.provider_version
          FROM task_version_dependencies d JOIN task_versions t ON t.id=d.task_version_id
         WHERE t.task_id=:id AND t.version=:version AND d.method_id LIKE '@fn:%'
         ORDER BY d.method_id"""),
        {"id": task_id, "version": version},
    )
    return {split_method_id(key)[1]: dict(version=v, provider_id=pid, provider_version=pv) for key, v, pid, pv in rows}
