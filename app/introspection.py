"""Read-only dependency introspection, version diff, and usage queries (document 09)."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text
from app.dependencies import active_provider_runs, published_provider_task_refs, task_dependency_rows

from app.core.errors import (
    METHOD_VERSION_NOT_FOUND,
    PLUGIN_NOT_FOUND,
    TASK_VERSION_NOT_FOUND,
    EngineError,
)
from app.core.utils import definition_hash, json_loads
from app.storage.database import DatabaseBackend

# Top-level fields compared by the diff (document 09 section 3).
_DIFF_TOP_FIELDS = [
    "name", "description", "input_schema", "output_schema",
    "entry_node_id", "trigger_types", "settings", "metadata",
]


def _escape(path: str) -> str:
    return path.replace("~", "~0").replace("/", "~1")


def _json_equal(a: Any, b: Any) -> bool:
    return a == b and type(a) is type(b)


def _norm_field(value: Any) -> Any:
    return None if value is None else value


def task_version_diff(db: DatabaseBackend, task_id: str, version: str, against: str) -> dict:
    with db.read() as conn:
        left = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
            {"tid": task_id, "ver": version},
        ).fetchone()
        right = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
            {"tid": task_id, "ver": against},
        ).fetchone()
    if left is None:
        raise EngineError(TASK_VERSION_NOT_FOUND, f"Task version not found: {task_id}@{version}",
                          details=[{"task_id": task_id, "version": version}])
    if right is None:
        raise EngineError(TASK_VERSION_NOT_FOUND, f"Task version not found: {task_id}@{against}",
                          details=[{"task_id": task_id, "version": against}])
    left_def = json_loads(dict(left._mapping)["definition_json"], {})
    right_def = json_loads(dict(right._mapping)["definition_json"], {})

    changes: list[dict] = []

    left_nodes = {n.get("node_id"): n for n in left_def.get("nodes", [])}
    right_nodes = {n.get("node_id"): n for n in right_def.get("nodes", [])}
    for nid in sorted(set(left_nodes) | set(right_nodes)):
        if nid in right_nodes and nid not in left_nodes:
            changes.append({"path": f"/nodes/{_escape(nid)}", "change_type": "added",
                            "before": None, "after": right_nodes[nid]})
        elif nid in left_nodes and nid not in right_nodes:
            changes.append({"path": f"/nodes/{_escape(nid)}", "change_type": "removed",
                            "before": left_nodes[nid], "after": None})
        elif not _json_equal(left_nodes[nid], right_nodes[nid]):
            changes.append({"path": f"/nodes/{_escape(nid)}", "change_type": "changed",
                            "before": left_nodes[nid], "after": right_nodes[nid]})

    def edge_key(e: dict) -> tuple:
        return (e.get("source"), e.get("source_port", "out"), e.get("target"), e.get("target_port", "in"))

    left_edges = {edge_key(e): e for e in left_def.get("edges", [])}
    right_edges = {edge_key(e): e for e in right_def.get("edges", [])}
    for key in sorted(set(left_edges) | set(right_edges)):
        s, sp, t, tp = key
        path = f"/edges/{_escape(s)}/{_escape(sp)}/{_escape(t)}/{_escape(tp)}"
        if key in right_edges and key not in left_edges:
            changes.append({"path": path, "change_type": "added", "before": None, "after": right_edges[key]})
        elif key in left_edges and key not in right_edges:
            changes.append({"path": path, "change_type": "removed", "before": left_edges[key], "after": None})

    for field in _DIFF_TOP_FIELDS:
        lv = _norm_field(left_def.get(field))
        rv = _norm_field(right_def.get(field))
        if not _json_equal(lv, rv):
            changes.append({"path": f"/{_escape(field)}", "change_type": "changed",
                            "before": lv, "after": rv})

    from app.functions.registry import published_functions
    with db.read() as conn:
        before = published_functions(conn, task_id, version)
        after = published_functions(conn, task_id, against)
    for fid in sorted(before.keys() | after.keys()):
        if before.get(fid) != after.get(fid):
            changes.append({"path": "/functions/" + _escape(fid),
                            "change_type": "added" if fid not in before else "removed" if fid not in after else "changed",
                            "before": before.get(fid), "after": after.get(fid)})
    changes.sort(key=lambda c: c["path"])
    summary = {
        "nodes_added": sum(1 for c in changes if c["path"].startswith("/nodes/") and c["change_type"] == "added"),
        "nodes_removed": sum(1 for c in changes if c["path"].startswith("/nodes/") and c["change_type"] == "removed"),
        "nodes_changed": sum(1 for c in changes if c["path"].startswith("/nodes/") and c["change_type"] == "changed"),
        "edges_added": sum(1 for c in changes if c["path"].startswith("/edges/") and c["change_type"] == "added"),
        "edges_removed": sum(1 for c in changes if c["path"].startswith("/edges/") and c["change_type"] == "removed"),
        "fields_changed": sum(1 for c in changes if not c["path"].startswith(("/nodes/", "/edges/"))),
    }
    return {"task_id": task_id, "from_version": version, "to_version": against,
            "summary": summary, "changes": changes}


def version_dependencies(db: DatabaseBackend, registry: Any, task_id: str, version: str) -> dict:
    with db.read() as conn:
        row = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
            {"tid": task_id, "ver": version},
        ).fetchone()
    if row is None:
        raise EngineError(TASK_VERSION_NOT_FOUND, f"Task version not found: {task_id}@{version}",
                          details=[{"task_id": task_id, "version": version}])
    m = dict(row._mapping)
    status = m["status"]
    items: list[dict] = []
    unresolved: list[dict] = []
    functions = []
    if status in ("published", "deprecated"):
        with db.read() as conn:
            deps = task_dependency_rows(conn, m["id"])
        for dm in deps:
            if dm.kind == "function":
                functions.append(dict(
                    function_id=dm.identifier, version=dm.version,
                    provider_id=dm.provider_id, provider_version=dm.provider_version,
                ))
                continue
            reg = registry.get_method_row(dm.identifier, dm.version)
            if reg is None:
                unresolved.append({"method_id": dm.identifier, "method_version": dm.version,
                                   "reason": "METHOD_NOT_REGISTERED"})
            else:
                items.append({
                    "method_id": dm.identifier, "method_version": dm.version,
                    "provider_type": dm.provider_type, "provider_id": dm.provider_id,
                    "provider_version": dm.provider_version, "status": reg["status"],
                })
        persisted = True
    else:
        definition = json_loads(m["definition_json"], {})
        refs: set = set()
        for node in definition.get("nodes", []):
            cfg = node.get("config") or {}
            if node.get("node_type") == "method" and cfg.get("method_id") and cfg.get("method_version"):
                refs.add((cfg["method_id"], cfg["method_version"]))
        for mid, mver in sorted(refs):
            reg = registry.get_method_row(mid, mver)
            if reg is None:
                unresolved.append({"method_id": mid, "method_version": mver, "reason": "METHOD_NOT_REGISTERED"})
            else:
                items.append({
                    "method_id": mid, "method_version": mver,
                    "provider_type": reg["provider_type"], "provider_id": reg["provider_id"],
                    "provider_version": reg["provider_version"], "status": reg["status"],
                })
        persisted = False
    functions.sort(key=lambda x: (x["function_id"], x["version"]))
    items.sort(key=lambda x: (x["method_id"], x["method_version"]))
    unresolved.sort(key=lambda x: (x["method_id"], x["method_version"]))
    return {
        "task_id": task_id, "version": version, "status": status,
        "definition_hash": m["definition_hash"], "persisted": persisted, "functions": functions,
        "items": items, "unresolved": unresolved,
    }


def method_version_usages(db: DatabaseBackend, registry: Any, method_id: str, version: str,
                          *, status_filter: Optional[str] = None, task_id: Optional[str] = None,
                          page: int = 1, page_size: int = 20) -> dict:
    if registry.get_method_row(method_id, version) is None:
        raise EngineError(METHOD_VERSION_NOT_FOUND, f"Method version not found: {method_id}@{version}",
                          details=[{"method_id": method_id, "version": version}])
    statuses = None
    if status_filter:
        statuses = {s for s in status_filter.split(",") if s in ("draft", "published", "deprecated")}
    matches: dict[tuple[str, str], dict] = {}
    with db.read() as conn:
        dep_sql = (
            "SELECT tv.task_id, tv.version, tv.status, tv.definition_hash"
            " FROM task_version_dependencies d JOIN task_versions tv ON tv.id = d.task_version_id"
            " WHERE d.method_id=:mid AND d.method_version=:ver"
        )
        params: dict[str, Any] = {"mid": method_id, "ver": version}
        if task_id is not None:
            dep_sql += " AND tv.task_id=:tid"
            params["tid"] = task_id
        for r in conn.execute(text(dep_sql), params):
            m = r._mapping
            if statuses is not None and m["status"] not in statuses:
                continue
            matches[(m["task_id"], m["version"])] = {
                "task_id": m["task_id"], "version": m["version"],
                "status": m["status"], "definition_hash": m["definition_hash"],
            }
        # Draft definitions are not fully mirrored in the dependency table; decode
        # them only when draft results can be part of the answer.
        if statuses is None or "draft" in statuses:
            draft_sql = (
                "SELECT task_id, version, definition_json, definition_hash"
                " FROM task_versions WHERE status='draft'"
            )
            if task_id is not None:
                draft_sql += " AND task_id=:tid"
            for r in conn.execute(text(draft_sql), {"tid": task_id} if task_id is not None else {}):
                dm = r._mapping
                key = (dm["task_id"], dm["version"])
                if key in matches and matches[key]["status"] == "draft":
                    continue
                definition = json_loads(dm["definition_json"], {})
                for node in definition.get("nodes", []):
                    cfg = node.get("config") or {}
                    if (node.get("node_type") == "method" and cfg.get("method_id") == method_id
                            and cfg.get("method_version") == version):
                        matches[key] = {
                            "task_id": dm["task_id"], "version": dm["version"],
                            "status": "draft", "definition_hash": dm["definition_hash"],
                        }
                        break
    ordered = [matches[key] for key in sorted(matches)]
    total = len(ordered)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size,
            "items": ordered[start:start + page_size]}


def plugin_version_usages(db: DatabaseBackend, plugin_id: str, version: str) -> dict:
    with db.read() as conn:
        pv = conn.execute(
            text("SELECT 1 FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"),
            {"pid": plugin_id, "ver": version},
        ).fetchone()
    if pv is None:
        raise EngineError(PLUGIN_NOT_FOUND, f"Plugin version not found: {plugin_id}@{version}",
                          details=[{"plugin_id": plugin_id, "version": version}])
    task_versions: list[dict] = []
    routes: list[dict] = []
    schedules: list[dict] = []
    with db.read() as conn:
        refs = published_provider_task_refs(conn, "plugin", plugin_id, version)
        seen_versions: set[tuple[str, str]] = set()
        for ref in refs:
            key = (ref["task_id"], ref["task_version"])
            if key in seen_versions:
                continue
            seen_versions.add(key)
            task_versions.append({
                "task_id": ref["task_id"], "version": ref["task_version"],
                "status": ref["status"], "definition_hash": ref["definition_hash"],
            })
        def related(table):
            return conn.execute(text(
                f"SELECT resource.* FROM {table} resource JOIN ("
                " SELECT DISTINCT tv.task_id,tv.version FROM task_version_dependencies d"
                " JOIN task_versions tv ON tv.id=d.task_version_id WHERE d.provider_type='plugin'"
                " AND d.provider_id=:pid AND d.provider_version=:ver AND tv.status IN ('published','deprecated')"
                ") refs ON refs.task_id=resource.task_id AND refs.version=resource.task_version"),
                {"pid": plugin_id, "ver": version}).mappings()

        for row in related("routes"):
            routes.append(dict(route_id=row.route_id, path=row.path, http_method=row.http_method,
                               enabled=bool(row.enabled), task_id=row.task_id, task_version=row.task_version))
        for row in related("schedules"):
            schedules.append(dict(schedule_id=row.schedule_id, name=row.name, enabled=bool(row.enabled),
                                  task_id=row.task_id, task_version=row.task_version))
        active = len(active_provider_runs(conn, "plugin", plugin_id, version))
    task_versions.sort(key=lambda x: x["task_id"])
    routes.sort(key=lambda x: x["route_id"])
    schedules.sort(key=lambda x: x["schedule_id"])
    return {"task_versions": task_versions, "routes": routes, "schedules": schedules,
            "active_runs": int(active)}
