"""Global Method Registry (spec section 7).

Single source of truth for every callable Method — built-in or plugin-provided.
Persistence lives in the ``method_registry`` table; runtime executors are kept
in memory for built-ins and resolved through the Plugin Manager for plugins.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from app.core.config import ENGINE_API_VERSION
from app.core.errors import (
    FROZEN_PROVIDER_UNAVAILABLE,
    METHOD_DISABLED,
    METHOD_NOT_FOUND,
    METHOD_VERSION_NOT_FOUND,
    EngineError,
)
from app.core.utils import json_dumps, json_loads, new_id, now_ts
from sqlalchemy import text

from app.methods.base import BaseMethod
from app.storage.database import DatabaseBackend
from app.plugins.backend import MethodRef

BUILTIN_PROVIDER_ID = "core"
BUILTIN_PROVIDER_VERSION = "1.0.0"


@dataclass
class ResolvedMethod:
    method: dict
    executor: BaseMethod | MethodRef
    provider_type: str


def method_row_to_dict(row: Any) -> Optional[dict]:
    if row is None:
        return None
    m = dict(row._mapping)
    return {
        "id": m["id"],
        "method_id": m["method_id"],
        "version": m["version"],
        "name": m["name"],
        "description": m.get("description") or "",
        "input_schema": json_loads(m.get("input_schema_json"), {}),
        "output_schema": json_loads(m.get("output_schema_json"), {}),
        "timeout": m.get("timeout"),
        "retry_policy": json_loads(m.get("retry_policy_json"), {"max_attempts": 1, "delay_seconds": 0}),
        "idempotency": m.get("idempotency") or "none",
        "side_effect": bool(m.get("side_effect")),
        "provider_type": m["provider_type"],
        "provider_id": m["provider_id"],
        "provider_version": m["provider_version"],
        "status": m["status"],
        "created_at": m.get("created_at"),
        "updated_at": m.get("updated_at"),
    }


def public_method_dict(row: dict) -> dict:
    d = dict(row)
    d.pop("id", None)
    return d


class MethodRegistry:
    def __init__(self, db: DatabaseBackend) -> None:
        self.db = db
        self._builtin_executors: dict[tuple[str, str], BaseMethod] = {}
        self._plugin_provider: Any = None  # PluginManager (duck-typed)

    def attach_plugin_provider(self, provider: Any) -> None:
        self._plugin_provider = provider

    # ------------------------------------------------------------------
    # builtins
    # ------------------------------------------------------------------
    def register_builtins(self, methods: list[BaseMethod]) -> None:
        now = now_ts()
        with self.db.transaction() as conn:
            for method in methods:
                meta = method.metadata()
                status = getattr(method, "registration_status", "available")
                self._builtin_executors[(meta["method_id"], meta["version"])] = method
                existing = conn.execute(
                    text("SELECT * FROM method_registry WHERE method_id=:mid AND version=:ver"),
                    {"mid": meta["method_id"], "ver": meta["version"]},
                ).fetchone()
                if existing is None:
                    conn.execute(
                        text(
                            "INSERT INTO method_registry (id, method_id, version, name, description, input_schema_json,"
                            " output_schema_json, timeout, retry_policy_json, idempotency, side_effect, provider_type,"
                            " provider_id, provider_version, status, created_at, updated_at)"
                            " VALUES (:id, :mid, :ver, :name, :desc, :ins, :outs, :timeout, :retry, :idem, :side,"
                            " 'builtin', :pid, :pver, :status, :now, :now)"
                        ),
                        {
                            "id": new_id("mth_"), "mid": meta["method_id"], "ver": meta["version"],
                            "name": meta["name"], "desc": meta["description"],
                            "ins": json_dumps(meta["input_schema"]), "outs": json_dumps(meta["output_schema"]),
                            "timeout": meta["timeout"], "retry": json_dumps(meta["retry_policy"]),
                            "idem": meta["idempotency"], "side": 1 if meta["side_effect"] else 0,
                            "pid": BUILTIN_PROVIDER_ID, "pver": BUILTIN_PROVIDER_VERSION,
                            "status": status, "now": now,
                        },
                    )
                elif existing._mapping["provider_type"] == "builtin":
                    conn.execute(
                        text(
                            "UPDATE method_registry SET name=:name, description=:desc, input_schema_json=:ins,"
                            " output_schema_json=:outs, timeout=:timeout, retry_policy_json=:retry, idempotency=:idem,"
                            " side_effect=:side, status=:status, updated_at=:now WHERE method_id=:mid AND version=:ver"
                        ),
                        {
                            "mid": meta["method_id"], "ver": meta["version"], "name": meta["name"],
                            "desc": meta["description"], "ins": json_dumps(meta["input_schema"]),
                            "outs": json_dumps(meta["output_schema"]), "timeout": meta["timeout"],
                            "retry": json_dumps(meta["retry_policy"]), "idem": meta["idempotency"],
                            "side": 1 if meta["side_effect"] else 0, "status": status, "now": now,
                        },
                    )

    # ------------------------------------------------------------------
    # metadata queries
    # ------------------------------------------------------------------
    def get_method_row(self, method_id: str, version: str) -> Optional[dict]:
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT * FROM method_registry WHERE method_id=:mid AND version=:ver"),
                {"mid": method_id, "ver": version},
            ).fetchone()
        return method_row_to_dict(row)

    def has_method_id(self, method_id: str) -> bool:
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT 1 FROM method_registry WHERE method_id=:mid LIMIT 1"),
                {"mid": method_id},
            ).fetchone()
        return row is not None

    def list_versions(self, method_id: str) -> Optional[list[dict]]:
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT * FROM method_registry WHERE method_id=:mid ORDER BY created_at, version"),
                {"mid": method_id},
            ).fetchall()
        if not rows and not self.has_method_id(method_id):
            return None
        return [method_row_to_dict(r) for r in rows]

    def list_methods(self, *, page: int = 1, page_size: int = 20, filters: Optional[dict] = None) -> tuple[int, list[dict]]:
        filters = filters or {}
        where = []
        params: dict[str, Any] = {}
        if filters.get("method_id"):
            where.append("method_id = :method_id")
            params["method_id"] = filters["method_id"]
        if filters.get("plugin_id"):
            where.append("provider_type = 'plugin' AND provider_id = :plugin_id")
            params["plugin_id"] = filters["plugin_id"]
        if filters.get("provider_type"):
            where.append("provider_type = :provider_type")
            params["provider_type"] = filters["provider_type"]
        if filters.get("status"):
            where.append("status = :status")
            params["status"] = filters["status"]
        if filters.get("version"):
            where.append("version = :version")
            params["version"] = filters["version"]
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            total = conn.execute(
                text(f"SELECT COUNT(*) AS c FROM method_registry{clause}"), params
            ).fetchone()._mapping["c"]
            rows = conn.execute(
                text(
                    f"SELECT * FROM method_registry{clause} ORDER BY method_id, created_at, version LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return int(total), [method_row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------
    # resolution
    # ------------------------------------------------------------------
    def resolve_for_new_run(self, method_id: str, version: str) -> dict:
        row = self.get_method_row(method_id, version)
        if row is None:
            if self.has_method_id(method_id):
                raise EngineError(METHOD_VERSION_NOT_FOUND, f"Method version not found: {method_id}@{version}",
                                  details=[{"method_id": method_id, "version": version}])
            raise EngineError(METHOD_NOT_FOUND, f"Method not found: {method_id}",
                              details=[{"method_id": method_id, "version": version}])
        if row["status"] != "available":
            raise EngineError(METHOD_DISABLED, f"Method {method_id}@{version} is not available (status={row['status']})",
                              details=[{"method_id": method_id, "version": version, "status": row["status"]}])
        if row["provider_type"] == "builtin":
            if (method_id, version) not in self._builtin_executors:
                raise EngineError(METHOD_DISABLED, f"Built-in method {method_id}@{version} is not loaded")
        elif row["provider_type"] == "plugin":
            if self._plugin_provider is None or not self._plugin_provider.is_provider_loaded(row["provider_id"], row["provider_version"]):
                raise EngineError(METHOD_DISABLED, f"Plugin method {method_id}@{version} provider is not loaded",
                                  details=[{"provider_id": row["provider_id"], "provider_version": row["provider_version"]}])
        return row

    def ensure_frozen_function(self, pin):
        if self._plugin_provider is None:
            raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, "No plugin provider")
        self._plugin_provider.ensure_frozen_function(pin)

    def resolve_for_frozen_run(self, dep: dict) -> ResolvedMethod:
        """Resolve a Method using the provider frozen in a Run's dependency snapshot."""
        method_id = dep.get("method_id")
        version = dep.get("method_version") or dep.get("version")
        provider_type = dep.get("provider_type")
        provider_id = dep.get("provider_id")
        provider_version = dep.get("provider_version")
        row = self.get_method_row(method_id, version)
        if provider_type == "builtin":
            executor = self._builtin_executors.get((method_id, version))
            if executor is None:
                raise EngineError(FROZEN_PROVIDER_UNAVAILABLE,
                                  f"Frozen provider unavailable for {method_id}@{version}: built-in executor missing",
                                  details=[{"method_id": method_id, "method_version": version, "provider_type": "builtin"}])
            if row is None:
                row = {
                    "method_id": method_id, "version": version, "name": method_id, "description": "",
                    "input_schema": {}, "output_schema": {}, "timeout": getattr(executor, "timeout", 30.0),
                    "retry_policy": getattr(executor, "retry_policy", {"max_attempts": 1, "delay_seconds": 0}),
                    "idempotency": getattr(executor, "idempotency", "none"), "side_effect": bool(getattr(executor, "side_effect", False)),
                    "provider_type": "builtin", "provider_id": provider_id, "provider_version": provider_version,
                    "status": "available",
                }
            return ResolvedMethod(method=row, executor=executor, provider_type="builtin")
        if provider_type == "plugin":
            if self._plugin_provider is None:
                raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, "plugin provider manager unavailable")
            descriptor = self._plugin_provider.get_frozen_descriptor(provider_id, provider_version, method_id, version)
            if descriptor is None:
                raise EngineError(FROZEN_PROVIDER_UNAVAILABLE,
                                  f"Frozen provider unavailable for {method_id}@{version} (plugin {provider_id}@{provider_version})",
                                  details=[{"method_id": method_id, "method_version": version, "provider_type": "plugin",
                                            "provider_id": provider_id, "provider_version": provider_version}])
            if row is None or (row.get("provider_type"), row.get("provider_id"), row.get("provider_version")) != (
                    "plugin", provider_id, provider_version):
                meta = descriptor.metadata
                if meta is None:
                    raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, f"Method metadata missing for {method_id}@{version}")
                row = dict(meta)
                row.update({"provider_type": "plugin", "provider_id": provider_id, "provider_version": provider_version, "status": "disabled"})
            return ResolvedMethod(method=row, executor=descriptor.ref, provider_type="plugin")
        raise EngineError(FROZEN_PROVIDER_UNAVAILABLE, f"Unknown provider type '{provider_type}' in dependency snapshot")

    def check_frozen_availability(self, dependency_snapshot: dict) -> Optional[str]:
        """Return an error message if any frozen dependency cannot be resolved (no execution)."""
        for dep in dependency_snapshot.get("methods", []):
            try:
                self.resolve_for_frozen_run(dep)
            except EngineError as exc:
                return exc.message
        return None

    def build_dependency_snapshot(self, task_id: str, task_version: str, definition_hash: str, method_refs: list[tuple[str, str]]) -> dict:
        methods = []
        for method_id, version in method_refs:
            row = self.resolve_for_new_run(method_id, version)
            methods.append({
                "method_id": row["method_id"],
                "method_version": row["version"],
                "provider_type": row["provider_type"],
                "provider_id": row["provider_id"],
                "provider_version": row["provider_version"],
            })
        from app.functions.registry import snapshot
        with self.db.read() as conn:
            functions=snapshot(conn,task_id,task_version)
        return {
            **({"functions":functions,"expression_language":"dc1"} if functions else {}),
            "task_id": task_id,
            "task_version": task_version,
            "definition_hash": definition_hash,
            "engine_api_version": ENGINE_API_VERSION,
            "methods": methods,
        }

    # ------------------------------------------------------------------
    # plugin method registration helpers (called by PluginManager inside its tx)
    # ------------------------------------------------------------------
    def find_method_conflicts(self, conn, methods: list[dict], *, exclude_provider: Optional[tuple[str, str]] = None) -> list[dict]:
        conflicts = []
        for m in methods:
            row = conn.execute(
                text("SELECT * FROM method_registry WHERE method_id=:mid AND version=:ver"),
                {"mid": m["method_id"], "ver": m["version"]},
            ).fetchone()
            if row is not None:
                rm = row._mapping
                if exclude_provider and rm["provider_type"] == "plugin" and rm["provider_id"] == exclude_provider[0] and rm["provider_version"] == exclude_provider[1]:
                    continue
                conflicts.append({
                    "method_id": m["method_id"], "version": m["version"],
                    "conflict_with": {"provider_type": rm["provider_type"], "provider_id": rm["provider_id"], "provider_version": rm["provider_version"]},
                })
        return conflicts
