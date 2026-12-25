"""Capability bundles (document 16): plugin ``resources`` preview and apply."""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.errors import (
    BUNDLE_IMPORT_CONFLICT,
    BUNDLE_LIMIT_EXCEEDED,
    BUNDLE_MANIFEST_INVALID,
    INVALID_STATE,
    PLUGIN_NOT_FOUND,
    EngineError,
)
from app.core.utils import canonical_json, json_loads, new_id, now_ts, sha256_bytes
from app.storage.database import DatabaseBackend

from app.storage.business_plan import KINDS as BUSINESS, validate as validate_business
from app.core.utils import sha256_bytes
ALL = ("tasks","routes","schedules",*BUSINESS)


class ResourceSnapshot(dict):
    """Immutable-ish view of one package's declared resources.

    Maps resource path -> entry and also indexes entries by (kind, key). The
    manifest text/digest is retained so apply can abort if package identity changed.
    """

    def __init__(self, entries, *, manifest_json="", manifest_digest="", by_key=None):
        super().__init__(entries)
        self.manifest_json = manifest_json
        self.manifest_digest = manifest_digest
        self.by_key = by_key or {}


def _entry_key(kind: str, content: Any) -> Optional[str]:
    if not isinstance(content, dict):
        return None
    if kind == "task":
        task_id, version = content.get("task_id"), content.get("version")
        if isinstance(task_id, str) and isinstance(version, str):
            return f"{task_id}@{version}"
        return None
    key = content.get("key")
    return key if isinstance(key, str) else None

RESOURCE_LIMITS = {
    "tasks": 50, "routes": 50, "schedules": 50, "total": 100,
    "single_file_bytes": 262144, "total_bytes": 2097152,
}
KINDS = ("task", "route", "schedule")


def _resource_kind_of_path(path: str) -> Optional[str]:
    # path like resources/tasks/x.json -> kind task
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "resources" and parts[1] in ("tasks", "routes", "schedules"):
        return parts[1][:-1]  # "tasks" -> "task"
    return None


def validate_resources_manifest(manifest: dict, file_paths: list[str]) -> None:
    """Upload-time structural validation of the manifest ``resources`` section."""
    resources = manifest.get("resources")
    if resources is None:
        return
    if not isinstance(resources, dict):
        raise EngineError(BUNDLE_MANIFEST_INVALID, "manifest.resources must be an object")
    unknown = sorted(set(resources.keys()) - set(ALL))
    if unknown:
        raise EngineError(BUNDLE_MANIFEST_INVALID,
                          f"manifest.resources has unknown keys: {', '.join(unknown)}")
    declared: dict[str, list[str]] = {}
    counts = {"tasks": 0, "routes": 0, "schedules": 0}
    all_paths: list[str] = []
    for key in ALL:
        arr = resources.get(key, [])
        if not isinstance(arr, list) or any(not isinstance(x, str) for x in arr):
            raise EngineError(BUNDLE_MANIFEST_INVALID, f"manifest.resources.{key} must be an array of strings")
        counts[key] = len(arr)
        for p in arr:
            if not p.startswith(f"resources/{key}/"):
                raise EngineError(BUNDLE_MANIFEST_INVALID,"Resource kind mismatch")
            _validate_resource_path(p, all_paths, file_paths)
            all_paths.append(p)
            declared.setdefault(key, []).append(p)
    # limits
    total = sum(counts.values())
    for limit_key, key in (("tasks", "tasks"), ("routes", "routes"), ("schedules", "schedules"), ("total", None)):
        limit = RESOURCE_LIMITS[limit_key]
        actual = total if key is None else counts[key]
        if actual > limit:
            raise EngineError(BUNDLE_LIMIT_EXCEEDED, f"Resource {limit_key} limit exceeded",
                              details={"limit": limit_key, "limit_value": limit, "actual": actual})
    # JSON object parsing
    if sum(len(_read_file_bytes(p,file_paths) or b"") for p in all_paths)>RESOURCE_LIMITS["total_bytes"]:
        raise EngineError(BUNDLE_LIMIT_EXCEEDED,"Resource files exceed aggregate limit")
    for p in all_paths:
        content = _read_file_bytes(p, file_paths)
        if content is None:
            raise EngineError(BUNDLE_MANIFEST_INVALID, f"Resource file not found: {p}",
                              details={"reason": "INVALID_RESOURCE_JSON", "path": p})
        if len(content) > RESOURCE_LIMITS["single_file_bytes"]:
            raise EngineError(BUNDLE_LIMIT_EXCEEDED, "Resource file too large",
                              details={"limit": "single_file_bytes",
                                       "limit_value": RESOURCE_LIMITS["single_file_bytes"],
                                       "actual": len(content)})
        try:
            parsed = json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise EngineError(BUNDLE_MANIFEST_INVALID, f"Resource file is not valid JSON: {p}",
                              details={"reason": "INVALID_RESOURCE_JSON", "path": p, "message": str(exc)})
        if p.split("/")[1] in BUSINESS:
            try:
                validate_business(p.split("/")[1],parsed)
            except (TypeError,KeyError,ValueError,OverflowError) as exc:
                raise EngineError(BUNDLE_MANIFEST_INVALID,"Invalid business resource") from exc
        if not isinstance(parsed, dict):
            raise EngineError(BUNDLE_MANIFEST_INVALID, f"Resource file must be a JSON object: {p}",
                              details={"reason": "INVALID_RESOURCE_JSON", "path": p, "message": "not an object"})


def _validate_resource_path(p: str, all_paths: list[str], file_paths: list[str]) -> None:
    if not isinstance(p, str) or not p.startswith("resources/") or not p.endswith(".json"):
        raise EngineError(BUNDLE_MANIFEST_INVALID, f"Invalid resource path: {p}")
    if len(p) > 255 or "\\" in p or "\x00" in p:
        raise EngineError(BUNDLE_MANIFEST_INVALID, f"Invalid resource path: {p}")
    if p in all_paths:
        raise EngineError(BUNDLE_MANIFEST_INVALID, "Duplicate resource path",
                          details={"reason": "DUPLICATE_PATH", "path": p})
    for seg in p.split("/"):
        if seg in ("", ".", ".."):
            raise EngineError(BUNDLE_MANIFEST_INVALID, f"Invalid resource path: {p}")


def _read_file_bytes(path: str, file_paths: list[str]) -> Optional[bytes]:
    # file_paths is a list of (relpath, bytes) tuples
    for rel, data in file_paths:
        if rel == path:
            return data
    return None


class BundleService:
    def __init__(self, db: DatabaseBackend, settings: Any, plugin_manager: Any, task_service: Any,
                 route_service: Any, schedule_service: Any, registry: Any) -> None:
        self.db = db
        self.settings = settings
        self.plugin_manager = plugin_manager
        self.task_service = task_service
        self.route_service = route_service
        self.schedule_service = schedule_service
        self.registry = registry

    def _get_plugin_version(self, plugin_id: str, version: str) -> dict:
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT * FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"),
                {"pid": plugin_id, "ver": version},
            ).fetchone()
        if row is None:
            raise EngineError(PLUGIN_NOT_FOUND, f"Plugin version not found: {plugin_id}@{version}",
                              details=[{"plugin_id": plugin_id, "version": version}])
        return dict(row._mapping)

    def _load_resource_files(self, plugin_id: str, version: str) -> ResourceSnapshot:
        pv = self._get_plugin_version(plugin_id, version)
        if pv["status"] not in ("uploaded", "enabled", "disabled"):
            raise EngineError(INVALID_STATE, f"Plugin version is {pv['status']}",
                              details={"plugin_status": pv["status"]})
        manifest_json = pv["manifest_json"] or ""
        manifest = json_loads(manifest_json, {})
        resources = manifest.get("resources") or {}
        install_path = self.plugin_manager.resolve_install_path(plugin_id, version, pv.get("install_path"))
        files: dict[str, dict] = {}
        by_key: dict[tuple[str, str], dict] = {}
        for key in ALL:
            for rel in resources.get(key, []):
                kind = key[:-1]
                data = self._read_install_file(install_path, rel)
                if data is None:
                    raise EngineError(INVALID_STATE, "Bundle resource file missing",
                                      details={"reason": "BUNDLE_FILES_MISSING", "path": rel})
                try:
                    content = json.loads(data.decode("utf-8"))
                except Exception:  # noqa: BLE001 - surfaced as a validation item
                    content = None
                entry = {"kind": kind, "path": rel, "data": data, "content": content}
                resource_key = _entry_key(kind, content)
                entry["key"] = resource_key
                if resource_key is not None:
                    if (kind, resource_key) in by_key:
                        raise EngineError(BUNDLE_IMPORT_CONFLICT, "Duplicate resource key in package",
                                          details={"kind": kind, "key": resource_key,
                                                   "paths": [by_key[(kind, resource_key)]["path"], rel]})
                    by_key[(kind, resource_key)] = entry
                files[rel] = entry
        return ResourceSnapshot(
            files, manifest_json=manifest_json,
            manifest_digest="sha256:" + sha256_bytes(manifest_json.encode("utf-8")),
            by_key=by_key,
        )

    @staticmethod
    def _read_install_file(install_path: Optional[str], rel: str) -> Optional[bytes]:
        if not install_path:
            return None
        import os
        full = os.path.join(install_path, rel)
        if not os.path.isfile(full):
            return None
        with open(full, "rb") as fh:
            return fh.read()

    def declared_resources(self, plugin_id: str, version: str) -> dict:
        pv = self._get_plugin_version(plugin_id, version)
        manifest = json_loads(pv["manifest_json"], {})
        resources = manifest.get("resources") or {}
        declared = {"tasks": list(resources.get("tasks", [])), "routes": list(resources.get("routes", [])),
                    "schedules": list(resources.get("schedules", []))}
        declared.update({k:resources[k] for k in BUSINESS if k in resources})
        counts = {"tasks": len(declared["tasks"]), "routes": len(declared["routes"]),
                  "schedules": len(declared["schedules"]), "total": sum(len(v) for v in declared.values())}
        counts.update({k:len(declared[k]) for k in BUSINESS if k in declared})
        return {"plugin_id": plugin_id, "version": version, "declared": declared, "counts": counts}

    def preview(self, plugin_id, version, prune=False, *, include=None,actor="anonymous"):
        if set(self.declared_resources(plugin_id,version)["declared"]).intersection(BUSINESS):
            return self.plans.preview(plugin_id,version,self.plans.options(prune,include),actor)
        return self._preview(plugin_id,version,prune)

    def _preview(self, plugin_id, version, prune=False):
        with self.plugin_manager.package_guard():
            files = self._load_resource_files(plugin_id, version)
            with self.db.read() as conn:
                return self._decide(conn, plugin_id, version, prune, files)

    def _decide(self, conn, plugin_id, version, prune, files):
        manifest = conn.scalar(text(
            "SELECT manifest_json FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"
            " AND status IN ('uploaded','enabled','disabled')"), {"pid": plugin_id, "ver": version})
        if not manifest:
            raise EngineError(INVALID_STATE, "Package is no longer available")
        snapshot_manifest = getattr(files, "manifest_json", None)
        if snapshot_manifest is not None and snapshot_manifest != manifest:
            raise EngineError(INVALID_STATE, "Package manifest changed during operation")
        declared = json_loads(manifest, {}).get("resources") or {}
        items = []
        declared_keys: dict[str, set] = {"task": set(), "route": set(), "schedule": set()}
        for kind in ("task", "route", "schedule"):
            key = kind + "s"
            for path in declared.get(key, []):
                item = self._preview_item(conn, plugin_id, version, kind, path, files.get(path))
                if item.get("key"):
                    if item["key"] in declared_keys[kind]:
                        item.update(action="conflict", reason="RESOURCE_EXISTS")
                    declared_keys[kind].add(item["key"])
                items.append(item)
        # orphans
        items.extend(self._orphan_items(conn, plugin_id, declared_keys, prune))
        items.sort(key=lambda i: (KINDS.index(i["kind"]), i["key"]))
        summary = self._summarize(items)
        return {"bundle": {"plugin_id": plugin_id, "version": version},
                "summary": summary, "items": items}

    def _preview_item(self, conn, plugin_id: str, version: str, kind: str, path: str, file_entry: Optional[dict]) -> dict:
        if file_entry is None:
            return {"kind": kind, "key": path, "version": None, "action": "conflict",
                    "resource_type": _resource_type(kind), "resource_id": None, "current_revision": None,
                    "reason": "VALIDATION_FAILED", "details": [{"field": "path", "code": "BUNDLE_FILES_MISSING",
                                                                "message": path}], "resource_path": path}
        try:
            content = json.loads(file_entry["data"].decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"kind": kind, "key": path, "version": None, "action": "conflict",
                    "resource_type": _resource_type(kind), "resource_id": None, "current_revision": None,
                    "reason": "VALIDATION_FAILED", "details": [{"field": "path", "code": "BUNDLE_MANIFEST_INVALID",
                                                                "message": str(exc)}], "resource_path": path}
        if kind == "task":
            return self._preview_task(conn, plugin_id, version, content, path)
        if kind == "route":
            return self._preview_route(conn, plugin_id, version, content, path)
        return self._preview_schedule(conn, plugin_id, version, content, path)

    def _preview_task(self, conn, plugin_id: str, version: str, content: dict, path: str) -> dict:
        tid = content.get("task_id")
        tver = content.get("version")
        key = f"{tid}@{tver}"
        base = {"kind": "task", "key": key, "version": tver, "resource_type": "task_version",
                "resource_id": None, "current_revision": None, "resource_path": path}
        # namespace + semver + draft validation
        findings: list[dict] = []
        if not (isinstance(tid, str) and tid.startswith(plugin_id + ".")):
            findings.append({"field": "task_id", "code": "TASK_ID_NAMESPACE", "message": "task_id namespace violation"})
        if not (isinstance(tver, str) and re.match(r"^\d+\.\d+\.\d+$", tver)):
            findings.append({"field": "version", "code": "VALIDATION_FAILED", "message": "version must be semver"})
        from app.task_engine.validator import validate_task_draft
        draft_errors = validate_task_draft(content, self.settings.stream_limits)
        if not draft_errors and (content.get("settings") or {}).get("expression_language") == "dc1":
            from app.functions.registry import bind
            try:
                base["functions"] = [
                    {k: f[k] for k in ("function_id", "version", "provider_id", "provider_version")}
                    for f in bind(conn, content)
                ]
            except EngineError as exc:
                findings.append({"field": "settings.function_versions", "code": exc.code, "message": exc.message})
        findings.extend({"field": e.get("field"), "code": e.get("code"), "message": e.get("message")}
                        for e in draft_errors)
        if findings:
            base.update({"action": "conflict", "reason": "VALIDATION_FAILED", "details": findings})
            return base
        source_hash = "sha256:" + sha256_bytes(canonical_json(content).encode("utf-8"))
        existing = self._owned_row(conn, "task_versions", plugin_id, key)
        if existing:
            base["resource_id"] = existing.get("task_id")
            base["current_revision"] = existing.get("revision", 1)
            local = json_loads(existing.get("definition_json"), {})
            local_hash = "sha256:" + sha256_bytes(canonical_json(local).encode("utf-8"))
            stored_hash = existing.get("bundle_source_hash")
            if local_hash == source_hash:
                base.update({"action": "skip", "reason": None})
            elif local_hash != (stored_hash or ""):
                base.update({"action": "conflict", "reason": "RESOURCE_LOCALLY_MODIFIED"})
            elif existing.get("status") in ("published", "deprecated"):
                base.update({"action": "conflict", "reason": "RESOURCE_PUBLISHED_IMMUTABLE"})
            else:
                base.update({"action": "update", "reason": None})
            return base
        # natural key collision
        row = conn.execute(text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
                           {"tid": tid, "ver": tver}).fetchone()
        if row is not None:
            base.update({"action": "conflict", "reason": "RESOURCE_EXISTS",
                         "resource_id": row._mapping["task_id"], "current_revision": row._mapping["revision"]})
            return base
        base.update({"action": "create", "reason": None})
        return base

    def _preview_route(self, conn, plugin_id: str, version: str, content: dict, path: str) -> dict:
        key = content.get("key")
        base = {"kind": "route", "key": key, "version": None, "resource_type": "route",
                "resource_id": None, "current_revision": None, "resource_path": path}
        findings: list[dict] = []
        if not (isinstance(key, str) and re.match(r"^[A-Za-z0-9_.-]{1,64}$", key)):
            findings.append({"field": "key", "code": "VALIDATION_FAILED", "message": "key invalid"})
        rpath = content.get("path")
        if not (isinstance(rpath, str) and rpath.startswith(plugin_id + "/")):
            findings.append({"field": "path", "code": "ROUTE_PATH_NAMESPACE", "message": "path namespace violation"})
        if findings:
            base.update({"action": "conflict", "reason": "VALIDATION_FAILED", "details": findings})
            return base
        projection = {
            "key": key, "path": rpath, "http_method": content.get("http_method", "").upper(),
            "task_id": content.get("task_id"), "task_version": content.get("task_version"),
            "name": content.get("name", key), "config": content.get("config", {}),
        }
        source_hash = "sha256:" + sha256_bytes(canonical_json(projection).encode("utf-8"))
        existing = self._owned_row(conn, "routes", plugin_id, key)
        if existing:
            base["resource_id"] = existing.get("route_id")
            base["current_revision"] = existing.get("revision", 1)
            stored_hash = existing.get("bundle_source_hash")
            if self._route_local_hash(existing) == source_hash:
                base.update({"action": "skip", "reason": None})
            elif self._route_local_hash(existing) != (stored_hash or ""):
                base.update({"action": "conflict", "reason": "RESOURCE_LOCALLY_MODIFIED"})
            elif int(existing.get("enabled") or 0):
                base.update({"action": "conflict", "reason": "RESOURCE_ACTIVE"})
            else:
                base.update({"action": "update", "reason": None})
            return base
        row = conn.execute(text("SELECT * FROM routes WHERE path=:p AND http_method=:m"),
                           {"p": rpath, "m": content.get("http_method", "").upper()}).fetchone()
        if row is not None:
            base.update({"action": "conflict", "reason": "RESOURCE_EXISTS",
                         "resource_id": row._mapping["route_id"], "current_revision": row._mapping["revision"]})
            return base
        base.update({"action": "create", "reason": None})
        return base

    def _preview_schedule(self, conn, plugin_id: str, version: str, content: dict, path: str) -> dict:
        key = content.get("key")
        base = {"kind": "schedule", "key": key, "version": None, "resource_type": "schedule",
                "resource_id": None, "current_revision": None, "resource_path": path}
        projection = {
            "key": key, "name": content.get("name"), "cron_expression": content.get("cron_expression"),
            "timezone": content.get("timezone", "UTC"), "task_id": content.get("task_id"),
            "task_version": content.get("task_version"), "input": content.get("input", {}),
            "misfire_policy": content.get("misfire_policy", "skip"),
            "overlap_policy": content.get("overlap_policy", "skip"),
        }
        source_hash = "sha256:" + sha256_bytes(canonical_json(projection).encode("utf-8"))
        existing = self._owned_row(conn, "schedules", plugin_id, key)
        if existing:
            base["resource_id"] = existing.get("schedule_id")
            base["current_revision"] = existing.get("revision", 1)
            stored_hash = existing.get("bundle_source_hash")
            if self._sched_local_hash(existing) == source_hash:
                base.update({"action": "skip", "reason": None})
            elif self._sched_local_hash(existing) != (stored_hash or ""):
                base.update({"action": "conflict", "reason": "RESOURCE_LOCALLY_MODIFIED"})
            elif int(existing.get("enabled") or 0):
                base.update({"action": "conflict", "reason": "RESOURCE_ACTIVE"})
            else:
                base.update({"action": "update", "reason": None})
            return base
        base.update({"action": "create", "reason": None})
        return base

    def _owned_row(self, conn, table: str, plugin_id: str, key: str) -> Optional[dict]:
        row = conn.execute(
            text(f"SELECT * FROM {table} WHERE bundle_plugin_id=:pid AND bundle_resource_key=:key"),
            {"pid": plugin_id, "key": key},
        ).fetchone()
        return dict(row._mapping) if row is not None else None

    def _route_local_hash(self, row: dict) -> str:
        key = row.get("bundle_resource_key")
        projection = {"key": key, "path": row.get("path"), "http_method": row.get("http_method"),
                      "task_id": row.get("task_id"), "task_version": row.get("task_version"),
                      "name": row.get("name"), "config": json_loads(row.get("config_json"), {})}
        return "sha256:" + sha256_bytes(canonical_json(projection).encode("utf-8"))

    def _sched_local_hash(self, row: dict) -> str:
        key = row.get("bundle_resource_key")
        projection = {"key": key, "name": row.get("name"), "cron_expression": row.get("cron_expression"),
                      "timezone": row.get("timezone"), "task_id": row.get("task_id"),
                      "task_version": row.get("task_version"), "input": json_loads(row.get("input_json"), {}),
                      "misfire_policy": row.get("misfire_policy"), "overlap_policy": row.get("overlap_policy")}
        return "sha256:" + sha256_bytes(canonical_json(projection).encode("utf-8"))

    def _orphan_items(self, conn, plugin_id: str, declared_keys: dict[str, set], prune: bool) -> list[dict]:
        items: list[dict] = []
        for table, kind in (("task_versions", "task"), ("routes", "route"), ("schedules", "schedule")):
            rows = conn.execute(text(f"SELECT * FROM {table} WHERE bundle_plugin_id=:pid"),
                                {"pid": plugin_id}).fetchall()
            for r in rows:
                m = dict(r._mapping)
                key = m.get("bundle_resource_key")
                if key in declared_keys.get(kind, set()):
                    continue
                item = {"kind": kind, "key": key, "version": m.get("version") if kind == "task" else None,
                        "resource_type": _resource_type(kind),
                        "resource_id": m.get("task_id") if kind == "task" else
                                      (m.get("route_id") if kind == "route" else m.get("schedule_id")),
                        "current_revision": m.get("revision", 1), "resource_path": None}
                if not prune:
                    item.update({"action": "skip", "reason": "ORPHAN_NOT_PRUNED"})
                elif self._can_prune(conn, kind, m):
                    item.update(action="remove", reason=None)
                else:
                    item.update(action="skip", reason="ORPHAN_PROTECTED")
                items.append(item)
        return items

    def _can_prune(self, conn, kind, row):
        if kind == "task":
            if row["status"] != "draft" or conn.scalar(text(
                    "SELECT 1 FROM runs WHERE task_id=:task_id AND task_version=:version"
                    " AND status IN ('pending','running','waiting','cancelling','interrupted') LIMIT 1"), row):
                return False
            current = "sha256:" + sha256_bytes(canonical_json(json_loads(row["definition_json"], {})).encode())
        else:
            if row["enabled"]:
                return False
            current = self._route_local_hash(row) if kind == "route" else self._sched_local_hash(row)
        return current == row["bundle_source_hash"]

    def _summarize(self, items: list[dict]) -> dict:
        summary = {"create": 0, "update": 0, "unchanged": 0, "conflict": 0, "orphan": 0}
        for it in items:
            if it["action"] == "create":
                summary["create"] += 1
            elif it["action"] == "update":
                summary["update"] += 1
            elif it["action"] == "conflict":
                summary["conflict"] += 1
            elif it["action"] == "remove":
                summary["orphan"] += 1
            elif it["reason"] in ("ORPHAN_NOT_PRUNED", "ORPHAN_PROTECTED"):
                summary["orphan"] += 1
            else:
                summary["unchanged"] += 1
        return summary

    def apply(self, plugin_id: str, version: str, prune: bool = False, *, include=None,plan_id=None,
              actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
        if set(self.declared_resources(plugin_id,version)["declared"]).intersection(BUSINESS):
            return self.plans.apply(plugin_id,version,self.plans.options(prune,include),actor,plan_id,request_id)
        with self.plugin_manager.package_guard():
            files = self._load_resource_files(plugin_id, version)
            with self.db.transaction() as conn:
                preview = self._decide(conn, plugin_id, version, prune, files)
                if preview["summary"]["conflict"]:
                    raise EngineError(BUNDLE_IMPORT_CONFLICT, "Bundle import has conflicts", details=preview)
                changed = any(it["action"] in ("create", "update", "remove") for it in preview["items"])
                self._apply_items(conn, plugin_id, version, preview, actor, request_id, changed, files)
        return preview

    def _apply_items(self, conn, plugin_id, version, preview, actor, request_id, changed, files=None):
        if files is None:
            files = self._load_resource_files(plugin_id, version)
        tables = {"task": "task_versions", "route": "routes", "schedule": "schedules"}
        for item in preview["items"]:
            if item["kind"] not in tables or not item.get("resource_path"):
                continue
            entry = files[item["resource_path"]]
            content = entry.get("content") if "content" in entry else json.loads(entry["data"])
            if (entry["kind"] != item["kind"] or _key_of(entry) != item["key"]
                    or _entry_key(item["kind"], content) != item["key"]):
                raise EngineError(BUNDLE_IMPORT_CONFLICT, "Package resource changed", details=preview)
            if item["action"] == "create":
                self._apply_create(conn, plugin_id, version, item, actor, content)
            elif item["action"] == "update":
                self._apply_update(conn, plugin_id, version, item, actor, content)
            if item["action"] in ("skip", "update"):
                table = tables[item["kind"]]
                row = self._owned_row(conn, table, plugin_id, item["key"])
                if item["kind"] == "task":
                    digest = "sha256:" + sha256_bytes(canonical_json(content).encode())
                else:
                    digest = self._route_local_hash(row) if item["kind"] == "route" else self._sched_local_hash(row)
                if row["bundle_plugin_version"] != version or row["bundle_source_hash"] != digest:
                    conn.execute(text(f"UPDATE {table} SET bundle_plugin_version=:v,bundle_source_hash=:h"
                                      " WHERE bundle_plugin_id=:p AND bundle_resource_key=:k"),
                                 {"v": version, "h": digest, "p": plugin_id, "k": item["key"]})
        for kind in ("schedule", "route", "task"):
            table = tables[kind]
            for item in preview["items"]:
                if item["kind"] != kind or item["action"] != "remove":
                    continue
                row = self._owned_row(conn, table, plugin_id, item["key"])
                if not row or not self._can_prune(conn, kind, row):
                    raise EngineError(BUNDLE_IMPORT_CONFLICT, "Orphan is protected", details=preview)
                if kind == "task":
                    conn.execute(text("DELETE FROM task_version_dependencies WHERE task_version_id=:id"), row)
                removed = conn.execute(
                    text(f"DELETE FROM {table} WHERE bundle_plugin_id=:p AND bundle_resource_key=:k"),
                    {"p": plugin_id, "k": item["key"]})
                if removed.rowcount != 1:
                    raise EngineError(BUNDLE_IMPORT_CONFLICT, "Orphan changed during apply",
                                      details={"kind": kind, "key": item["key"]})
                if kind == "task":
                    conn.execute(text("DELETE FROM tasks WHERE task_id=:task_id AND NOT EXISTS"
                                      " (SELECT 1 FROM task_versions WHERE task_id=:task_id)"), row)
        if changed:
            conn.execute(
                text("INSERT INTO bundle_imports (import_id, plugin_id, plugin_version, actor, request_id,"
                     " summary_json, created_at) VALUES (:id, :pid, :pv, :actor, :rid, :sum, :now)"),
                {"id": new_id("bim_"), "pid": plugin_id, "pv": version, "actor": actor,
                 "rid": request_id, "sum": json.dumps(preview["summary"]), "now": now_ts()},
            )
            record_audit(conn, actor, request_id, "BUNDLE_IMPORT", "plugin", plugin_id, version,
                         detail=preview["summary"])

    def _apply_create(self, conn, plugin_id, version, item, actor, content):
        now = now_ts()
        if item["kind"] == "task":
            source_hash = "sha256:" + sha256_bytes(canonical_json(content).encode("utf-8"))
            dhash = _definition_hash(content)
            conn.execute(
                text("INSERT INTO tasks (task_id, name, description, created_at, updated_at)"
                     " VALUES (:tid, :name, :desc, :now, :now) ON CONFLICT(task_id) DO UPDATE SET"
                     " name=excluded.name,description=excluded.description,updated_at=excluded.updated_at"),
                {"tid": content["task_id"], "name": content["name"], "desc": content.get("description") or "",
                 "now": now},
            )
            conn.execute(
                text("INSERT INTO task_versions (id, task_id, version, status, definition_json, definition_hash,"
                     " created_at, updated_at, revision, created_by, updated_by, bundle_plugin_id,"
                     " bundle_plugin_version, bundle_resource_key, bundle_source_hash)"
                     " VALUES (:id, :tid, :ver, 'draft', :def, :hash, :now, :now, 1, :actor, :actor, :pid, :pv, :key, :sh)"),
                {"id": new_id("tver_"), "tid": content["task_id"], "ver": content["version"],
                 "def": json.dumps(content, ensure_ascii=False), "hash": dhash, "now": now, "actor": actor,
                 "pid": plugin_id, "pv": version, "key": f"{content['task_id']}@{content['version']}",
                 "sh": source_hash},
            )
            item["resource_id"] = content["task_id"]
        elif item["kind"] == "route":
            item["resource_id"] = new_id("rte_")
            conn.execute(
                text("INSERT INTO routes (route_id, name, path, http_method, task_id, task_version, enabled,"
                     " config_json, created_at, updated_at, revision, created_by, updated_by, bundle_plugin_id,"
                     " bundle_plugin_version, bundle_resource_key, bundle_source_hash)"
                     " VALUES (:rid, :name, :path, :m, :tid, :tver, 0, :cfg, :now, :now, 1, :actor, :actor,"
                     " :pid, :pv, :key, :sh)"),
                {"rid": item["resource_id"], "name": content.get("name", item["key"]), "path": content["path"],
                 "m": content["http_method"].upper(), "tid": content["task_id"], "tver": content["task_version"],
                 "cfg": json.dumps(content.get("config", {})), "now": now, "actor": actor, "pid": plugin_id,
                 "pv": version, "key": item["key"],
                 "sh": "sha256:" + sha256_bytes(canonical_json({
                     "key": item["key"], "path": content["path"], "http_method": content["http_method"].upper(),
                     "task_id": content["task_id"], "task_version": content["task_version"],
                     "name": content.get("name", item["key"]), "config": content.get("config", {})}).encode("utf-8"))},
            )
        elif item["kind"] == "schedule":
            item["resource_id"] = new_id("sch_")
            conn.execute(
                text("INSERT INTO schedules (schedule_id, name, cron_expression, timezone, task_id, task_version,"
                     " input_json, enabled, misfire_policy, overlap_policy, last_fire_at, next_fire_at,"
                     " created_at, updated_at, revision, created_by, updated_by, bundle_plugin_id,"
                     " bundle_plugin_version, bundle_resource_key, bundle_source_hash)"
                     " VALUES (:sid, :name, :cron, :tz, :tid, :tver, :inp, 0, :mp, :op, NULL, NULL,"
                     " :now, :now, 1, :actor, :actor, :pid, :pv, :key, :sh)"),
                {"sid": item["resource_id"], "name": content["name"], "cron": content["cron_expression"],
                 "tz": content.get("timezone", "UTC"), "tid": content["task_id"], "tver": content["task_version"],
                 "inp": json.dumps(content.get("input", {})), "mp": content.get("misfire_policy", "skip"),
                 "op": content.get("overlap_policy", "skip"), "now": now, "actor": actor, "pid": plugin_id,
                 "pv": version, "key": item["key"],
                 "sh": "sha256:" + sha256_bytes(canonical_json({
                     "key": item["key"], "name": content["name"], "cron_expression": content["cron_expression"],
                     "timezone": content.get("timezone", "UTC"), "task_id": content["task_id"],
                     "task_version": content["task_version"], "input": content.get("input", {}),
                     "misfire_policy": content.get("misfire_policy", "skip"),
                     "overlap_policy": content.get("overlap_policy", "skip")}).encode("utf-8"))},
            )

    def _apply_update(self, conn, plugin_id, version, item, actor, content):
        now = now_ts()
        source_hash = "sha256:" + sha256_bytes(canonical_json(content).encode("utf-8"))
        if item["kind"] == "task":
            dhash = _definition_hash(content)
            result = conn.execute(
                text("UPDATE task_versions SET definition_json=:def, definition_hash=:hash, updated_at=:now,"
                     " revision=revision+1, updated_by=:actor, bundle_plugin_version=:pv, bundle_source_hash=:sh"
                     " WHERE task_id=:tid AND version=:ver AND status='draft'"),
                {"def": json.dumps(content, ensure_ascii=False), "hash": dhash, "now": now, "actor": actor,
                 "pv": version, "sh": source_hash, "tid": content["task_id"], "ver": content["version"]},
            )
            if result.rowcount != 1:
                raise EngineError(BUNDLE_IMPORT_CONFLICT, "Task version changed during apply",
                                  details={"kind": "task", "key": item["key"]})
            conn.execute(text("UPDATE tasks SET name=:name,description=:description,updated_at=:now"
                              " WHERE task_id=:task_id"),
                         {**content, "description": content.get("description") or "", "now": now})
            return
        common = ("name=:name, task_id=:task_id, task_version=:task_version, updated_at=:now,"
                  " revision=revision+1, updated_by=:actor, bundle_plugin_version=:pv")
        params = {**content, "name": content.get("name", item["key"]), "now": now, "actor": actor,
                  "pv": version, "id": item["resource_id"]}
        if item["kind"] == "route":
            result = conn.execute(
                text(f"UPDATE routes SET {common}, path=:path,http_method=:method,config_json=:cfg"
                     " WHERE route_id=:id AND enabled=0"),
                {**params, "method": content["http_method"].upper(), "cfg": json.dumps(content.get("config", {}))})
        else:
            result = conn.execute(
                text(f"UPDATE schedules SET {common}, cron_expression=:cron_expression, timezone=:tz,"
                     " input_json=:inp,misfire_policy=:mp,overlap_policy=:op,next_fire_at=NULL"
                     " WHERE schedule_id=:id AND enabled=0"),
                {**params, "tz": content.get("timezone", "UTC"), "inp": json.dumps(content.get("input", {})),
                 "mp": content.get("misfire_policy", "skip"), "op": content.get("overlap_policy", "skip")})
        if result.rowcount != 1:
            raise EngineError(BUNDLE_IMPORT_CONFLICT, "Resource changed during apply",
                              details={"kind": item["kind"], "key": item["key"]})


def _resource_type(kind: str) -> str:
    return {"task": "task_version", "route": "route", "schedule": "schedule"}[kind]


def _key_of(entry: dict) -> str:
    if "content" in entry and entry["content"] is not None:
        content = entry["content"]
    else:
        try:
            content = json.loads(entry["data"].decode("utf-8"))
        except Exception:  # noqa: BLE001
            return ""
    if entry["kind"] == "task":
        return f"{content.get('task_id')}@{content.get('version')}"
    return content.get("key", "")


def _definition_hash(definition: dict) -> str:
    from app.core.utils import definition_hash as _dh
    return _dh(definition)
