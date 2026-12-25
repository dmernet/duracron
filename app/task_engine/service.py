"""Task & Task Version management service (spec sections 5.17, 6, 9.4)."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text

from app.core.config import Settings
from app.core.errors import (
    REVISION_CONFLICT,
    TASK_NOT_FOUND,
    TASK_VALIDATION_ERROR,
    TASK_VERSION_EXISTS,
    TASK_VERSION_IMMUTABLE,
    TASK_VERSION_NOT_FOUND,
    TASK_VERSION_NOT_PUBLISHED,
    TRIGGER_TYPE_NOT_ALLOWED,
    EngineError,
)
from app.core.utils import definition_hash, json_dumps, json_loads, new_id, now_ts, ts_to_iso
from app.storage.database import DatabaseBackend
from app.task_engine.parser import parse_definition
from app.task_engine.validator import validate_task_draft, validate_task_publish
from app.audit import record_audit as _record_audit


def _check_revision(if_match: Optional[int], current: int, resource_type: str, resource_id: str) -> None:
    if if_match is not None and if_match != current:
        raise EngineError(
            REVISION_CONFLICT,
            "If-Match revision does not match the current resource revision",
            details={
                "resource_type": resource_type,
                "resource_id": resource_id,
                "expected_revision": if_match,
                "current_revision": current,
            },
        )


def _validation_error(errors: list[dict], message: str = "Task definition is invalid") -> EngineError:
    return EngineError(TASK_VALIDATION_ERROR, message, details=errors)


class TaskService:
    def __init__(self, db: DatabaseBackend, settings: Settings, registry: Any,
                 secret_service: Any = None, artifact_service: Any = None) -> None:
        self.db = db
        self.settings = settings
        self.registry = registry
        self.secret_service = secret_service
        self.artifact_service = artifact_service

    # ------------------------------------------------------------------
    # reference checks (documents 06/07)
    # ------------------------------------------------------------------
    def _reference_findings(self, raw: Any, require_exist: bool) -> list[dict]:
        findings: list[dict] = []
        if not isinstance(raw, dict):
            return findings
        if self.secret_service is not None:
            from app.references import validate_task_secret_refs
            findings.extend(validate_task_secret_refs(
                raw,
                secret_exists=self.secret_service.secret_exists,
                require_exist=require_exist,
            ))
        if self.artifact_service is not None:
            from app.references import validate_task_artifact_refs
            findings.extend(validate_task_artifact_refs(
                raw,
                artifact_exists=self.artifact_service.artifact_exists,
                require_exist=require_exist,
            ))
        from app.http_modes import validate_literals
        findings.extend(validate_literals(raw,self.settings))
        return findings

    def _validate_with_refs(self, raw: Any, require_exist: bool) -> None:
        errors = validate_task_draft(raw, self.settings.stream_limits)
        if errors:
            raise _validation_error(errors)
        ref_errors = self._reference_findings(raw, require_exist)
        if ref_errors:
            raise _validation_error(ref_errors)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _version_summary(m: dict) -> dict:
        return {
            "version": m["version"],
            "status": m["status"],
            "definition_hash": m["definition_hash"],
            "revision": m.get("revision", 1),
            "created_at": ts_to_iso(m.get("created_at")),
            "updated_at": ts_to_iso(m.get("updated_at")),
            "published_at": ts_to_iso(m.get("published_at")),
            "deprecated_at": ts_to_iso(m.get("deprecated_at")),
        }

    @staticmethod
    def _version_detail(m: dict) -> dict:
        d = {
            "task_id": m["task_id"],
            "version": m["version"],
            "status": m["status"],
            "definition_hash": m["definition_hash"],
            "revision": m.get("revision", 1),
            "created_by": m.get("created_by"),
            "updated_by": m.get("updated_by"),
            "created_at": ts_to_iso(m.get("created_at")),
            "updated_at": ts_to_iso(m.get("updated_at")),
            "published_at": ts_to_iso(m.get("published_at")),
            "deprecated_at": ts_to_iso(m.get("deprecated_at")),
            "definition": json_loads(m.get("definition_json"), {}),
        }
        return d

    def get_version_row(self, task_id: str, version: str) -> Optional[dict]:
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
                {"tid": task_id, "ver": version},
            ).fetchone()
        return dict(row._mapping) if row is not None else None

    def _require_task_row(self, conn: Any, task_id: str) -> dict:
        row = conn.execute(text("SELECT * FROM tasks WHERE task_id=:tid"), {"tid": task_id}).fetchone()
        if row is None:
            raise EngineError(TASK_NOT_FOUND, f"Task not found: {task_id}", details=[{"task_id": task_id}])
        return dict(row._mapping)

    def _require_version_row(self, conn: Any, task_id: str, version: str) -> dict:
        self._require_task_row(conn, task_id)
        row = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
            {"tid": task_id, "ver": version},
        ).fetchone()
        if row is None:
            raise EngineError(
                TASK_VERSION_NOT_FOUND,
                f"Task version not found: {task_id}@{version}",
                details=[{"task_id": task_id, "version": version}],
            )
        return dict(row._mapping)

    # ------------------------------------------------------------------
    # create / update / delete
    # ------------------------------------------------------------------
    def create_task(self, raw: Any, *, actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
        self._validate_with_refs(raw, require_exist=False)
        assert isinstance(raw, dict)
        task_id = raw["task_id"]
        version = raw["version"]
        now = now_ts()
        dhash = definition_hash(raw)
        with self.db.transaction() as conn:
            task_row = conn.execute(text("SELECT * FROM tasks WHERE task_id=:tid"), {"tid": task_id}).fetchone()
            existing = conn.execute(
                text("SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver"),
                {"tid": task_id, "ver": version},
            ).fetchone()
            if existing is not None:
                raise EngineError(
                    TASK_VERSION_EXISTS,
                    f"Task version already exists: {task_id}@{version}",
                    details=[{"task_id": task_id, "version": version,
                              "status": existing._mapping["status"]}],
                )
            if task_row is None:
                conn.execute(
                    text("INSERT INTO tasks (task_id, name, description, created_at, updated_at)"
                         " VALUES (:tid, :name, :desc, :now, :now)"),
                    {"tid": task_id, "name": raw["name"], "desc": raw.get("description") or "", "now": now},
                )
            else:
                conn.execute(
                    text("UPDATE tasks SET name=:name, description=:desc, updated_at=:now WHERE task_id=:tid"),
                    {"tid": task_id, "name": raw["name"], "desc": raw.get("description") or "", "now": now},
                )
            vid = new_id("tver_")
            conn.execute(
                text(
                    "INSERT INTO task_versions (id, task_id, version, status, definition_json, definition_hash,"
                    " created_at, updated_at, revision, created_by, updated_by)"
                    " VALUES (:id, :tid, :ver, 'draft', :def, :hash, :now, :now, 1, :actor, :actor)"
                ),
                {"id": vid, "tid": task_id, "ver": version, "def": json_dumps(raw), "hash": dhash,
                 "now": now, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "TASK_CREATE", "task_version",
                          f"{task_id}@{version}", version)
            row = conn.execute(text("SELECT * FROM task_versions WHERE id=:id"), {"id": vid}).fetchone()
            return self._version_detail(dict(row._mapping))

    def update_draft(self, task_id: str, version: str, raw: Any, *, actor: str = "anonymous",
                     request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        self._validate_with_refs(raw, require_exist=False)
        assert isinstance(raw, dict)
        if raw.get("task_id") != task_id or raw.get("version") != version:
            raise _validation_error([{
                "node_id": None, "field": "task_id/version", "code": "PATH_MISMATCH",
                "message": f"definition task_id/version must match the request path ({task_id}@{version})",
            }])
        now = now_ts()
        dhash = definition_hash(raw)
        with self.db.transaction() as conn:
            tv = self._require_version_row(conn, task_id, version)
            _check_revision(if_match, tv.get("revision", 1), "task_version", f"{task_id}@{version}")
            if tv["status"] != "draft":
                raise EngineError(
                    TASK_VERSION_IMMUTABLE,
                    f"Task version {task_id}@{version} is {tv['status']} and cannot be modified",
                    details=[{"task_id": task_id, "version": version, "status": tv["status"]}],
                )
            conn.execute(
                text("UPDATE task_versions SET definition_json=:def, definition_hash=:hash, updated_at=:now,"
                     " revision=revision+1, updated_by=:actor WHERE id=:id"),
                {"def": json_dumps(raw), "hash": dhash, "now": now, "id": tv["id"], "actor": actor},
            )
            conn.execute(
                text("UPDATE tasks SET name=:name, description=:desc, updated_at=:now WHERE task_id=:tid"),
                {"tid": task_id, "name": raw["name"], "desc": raw.get("description") or "", "now": now},
            )
            _record_audit(conn, actor, request_id, "TASK_UPDATE", "task_version",
                          f"{task_id}@{version}", version)
            row = conn.execute(text("SELECT * FROM task_versions WHERE id=:id"), {"id": tv["id"]}).fetchone()
            return self._version_detail(dict(row._mapping))

    def delete_draft(self, task_id: str, version: str, *, actor: str = "anonymous",
                     request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            tv = self._require_version_row(conn, task_id, version)
            if if_match is not None:
                _check_revision(if_match, tv.get("revision", 1), "task_version", f"{task_id}@{version}")
            if tv["status"] != "draft":
                raise EngineError(
                    TASK_VERSION_IMMUTABLE,
                    f"Only draft task versions can be deleted (status={tv['status']})",
                    details=[{"task_id": task_id, "version": version, "status": tv["status"]}],
                )
            conn.execute(text("DELETE FROM task_version_dependencies WHERE task_version_id=:id"), {"id": tv["id"]})
            conn.execute(text("DELETE FROM task_versions WHERE id=:id"), {"id": tv["id"]})
            remaining = conn.execute(
                text("SELECT COUNT(*) AS c FROM task_versions WHERE task_id=:tid"), {"tid": task_id}
            ).fetchone()._mapping["c"]
            if int(remaining) == 0:
                conn.execute(text("DELETE FROM tasks WHERE task_id=:tid"), {"tid": task_id})
            _record_audit(conn, actor, request_id, "TASK_DELETE", "task_version",
                          f"{task_id}@{version}", version)
        return {"task_id": task_id, "version": version, "deleted": True}

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def list_tasks(self, *, page: int = 1, page_size: int = 20) -> dict:
        with self.db.read() as conn:
            total = conn.execute(text("SELECT COUNT(*) AS c FROM tasks")).fetchone()._mapping["c"]
            rows = conn.execute(
                text("SELECT * FROM tasks ORDER BY created_at ASC, task_id ASC LIMIT :limit OFFSET :offset"),
                {"limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
            items = []
            for r in rows:
                tm = dict(r._mapping)
                vrows = conn.execute(
                    text("SELECT * FROM task_versions WHERE task_id=:tid ORDER BY created_at ASC, version ASC"),
                    {"tid": tm["task_id"]},
                ).fetchall()
                items.append({
                    "task_id": tm["task_id"],
                    "name": tm["name"],
                    "description": tm.get("description") or "",
                    "created_at": ts_to_iso(tm.get("created_at")),
                    "updated_at": ts_to_iso(tm.get("updated_at")),
                    "version_count": len(vrows),
                    "versions": [self._version_summary(dict(vr._mapping)) for vr in vrows],
                })
        return {"total": int(total), "page": page, "page_size": page_size, "items": items}

    def get_task(self, task_id: str) -> dict:
        with self.db.read() as conn:
            tm = self._require_task_row(conn, task_id)
            rows = conn.execute(
                text("SELECT * FROM task_versions WHERE task_id=:tid ORDER BY created_at ASC, version ASC"),
                {"tid": task_id},
            ).fetchall()
        return {
            "task_id": tm["task_id"],
            "name": tm["name"],
            "description": tm.get("description") or "",
            "created_at": ts_to_iso(tm.get("created_at")),
            "updated_at": ts_to_iso(tm.get("updated_at")),
            "versions": [self._version_summary(dict(r._mapping)) for r in rows],
        }

    def get_task_version(self, task_id: str, version: str) -> dict:
        with self.db.read() as conn:
            tv = self._require_version_row(conn, task_id, version)
        return self._version_detail(tv)

    def export_with_functions(self, task_id: str, version: str) -> dict:
        from app.functions.registry import published_functions
        tv = self.get_task_version(task_id, version)
        with self.db.read() as conn:
            pins = published_functions(conn, task_id, version)
        return dict(definition=tv["definition"], definition_hash=tv["definition_hash"], functions=pins)

    def export_definition(self, task_id: str, version: str) -> dict:
        tv = self.get_task_version(task_id, version)
        return tv["definition"]

    # ------------------------------------------------------------------
    # validate / publish / deprecate
    # ------------------------------------------------------------------
    def validate(self, raw: Any, mode: str = "draft") -> dict:
        if mode not in ("draft", "publish"):
            raise EngineError(TASK_VALIDATION_ERROR, f"Unknown validation mode '{mode}'",
                              details=[{"field": "mode", "code": "INVALID_MODE"}])
        if mode == "draft":
            errors = validate_task_draft(raw, self.settings.stream_limits)
        else:
            if not isinstance(raw, dict):
                errors = validate_task_draft(raw, self.settings.stream_limits)
            else:
                errors = validate_task_publish(
                    raw,
                    resolve_method=self.registry.resolve_for_new_run,
                    get_task_version=lambda tid, ver: self._version_row_for_validation(tid, ver),
                    stream_limits=self.settings.stream_limits, max_subflow_depth=self.settings.max_subflow_depth,
                )
        if not errors:
            from app.http_modes import validate_literals
            errors.extend(validate_literals(raw,self.settings))
        if not errors and mode=="publish":
            from app.functions.registry import bind
            with self.db.read() as conn:
                bind(conn,raw)
        if errors:
            raise _validation_error(errors, "Task validation failed" if mode == "publish" else "Task definition is invalid")
        return {"valid": True, "mode": mode, "errors": []}

    def _version_row_for_validation(self, task_id: str, version: str) -> Optional[dict]:
        return self.get_version_row(task_id, version)

    def publish(self, task_id: str, version: str, *, actor: str = "anonymous",
                request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        now = now_ts()
        with self.db.transaction() as conn:
            tv = self._require_version_row(conn, task_id, version)
            _check_revision(if_match, tv.get("revision", 1), "task_version", f"{task_id}@{version}")
            if tv["status"] != "draft":
                raise EngineError(
                    TASK_VERSION_IMMUTABLE,
                    f"Task version {task_id}@{version} is already {tv['status']}",
                    details=[{"task_id": task_id, "version": version, "status": tv["status"]}],
                )
            raw = json_loads(tv["definition_json"], {})
            errors = validate_task_publish(
                raw,
                resolve_method=self.registry.resolve_for_new_run,
                get_task_version=self._version_row_for_validation,
                stream_limits=self.settings.stream_limits, max_subflow_depth=self.settings.max_subflow_depth,
            )
            if errors:
                raise _validation_error(errors, "Task publish validation failed")
            ref_errors = self._reference_findings(raw, require_exist=True)
            if ref_errors:
                raise _validation_error(ref_errors, "Task publish validation failed")
            defn = parse_definition(raw)
            from app.functions.registry import bind
            deps_to_insert = [("@fn:"+f["function_id"],f["version"],f["provider_type"],f["provider_id"],f["provider_version"])
                              for f in bind(conn,raw)]
            for mid, mver in defn.method_refs():
                mrow = self.registry.resolve_for_new_run(mid, mver)
                deps_to_insert.append((mid, mver, mrow["provider_type"], mrow["provider_id"], mrow["provider_version"]))
            conn.execute(text("DELETE FROM task_version_dependencies WHERE task_version_id=:id"), {"id": tv["id"]})
            for mid, mver, ptype, pid, pver in deps_to_insert:
                conn.execute(
                    text(
                        "INSERT INTO task_version_dependencies (id, task_version_id, method_id, method_version,"
                        " provider_type, provider_id, provider_version) VALUES (:id, :tvid, :mid, :mver, :pt, :pid, :pver)"
                    ),
                    {"id": new_id("dep_"), "tvid": tv["id"], "mid": mid, "mver": mver,
                     "pt": ptype, "pid": pid, "pver": pver},
                )
            conn.execute(
                text("UPDATE task_versions SET status='published', published_at=:now, updated_at=:now,"
                     " revision=revision+1, updated_by=:actor WHERE id=:id"),
                {"now": now, "id": tv["id"], "actor": actor},
            )
            conn.execute(text("UPDATE tasks SET updated_at=:now WHERE task_id=:tid"), {"now": now, "tid": task_id})
            _record_audit(conn, actor, request_id, "TASK_PUBLISH", "task_version",
                          f"{task_id}@{version}", version)
            row = conn.execute(text("SELECT * FROM task_versions WHERE id=:id"), {"id": tv["id"]}).fetchone()
            return self._version_detail(dict(row._mapping))

    def deprecate(self, task_id: str, version: str, *, actor: str = "anonymous",
                  request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        now = now_ts()
        with self.db.transaction() as conn:
            tv = self._require_version_row(conn, task_id, version)
            _check_revision(if_match, tv.get("revision", 1), "task_version", f"{task_id}@{version}")
            if tv["status"] == "deprecated":
                return self._version_detail(tv)
            if tv["status"] != "published":
                raise EngineError(
                    TASK_VERSION_NOT_PUBLISHED,
                    f"Task version {task_id}@{version} is not published (status={tv['status']})",
                    details=[{"task_id": task_id, "version": version, "status": tv["status"]}],
                )
            conn.execute(
                text("UPDATE task_versions SET status='deprecated', deprecated_at=:now, updated_at=:now,"
                     " revision=revision+1, updated_by=:actor WHERE id=:id"),
                {"now": now, "id": tv["id"], "actor": actor},
            )
            conn.execute(text("UPDATE tasks SET updated_at=:now WHERE task_id=:tid"), {"now": now, "tid": task_id})
            _record_audit(conn, actor, request_id, "TASK_DEPRECATE", "task_version",
                          f"{task_id}@{version}", version)
            row = conn.execute(text("SELECT * FROM task_versions WHERE id=:id"), {"id": tv["id"]}).fetchone()
            return self._version_detail(dict(row._mapping))

    # ------------------------------------------------------------------
    # helpers used by Run / Route / Schedule services
    # ------------------------------------------------------------------
    def get_runnable_version(self, task_id: str, version: str, *, trigger_type: str) -> tuple[dict, Any]:
        """Return (version row, TaskDefinition) for creating a new Run."""
        raw = self.get_task_version(task_id, version)  # raises TASK_NOT_FOUND / TASK_VERSION_NOT_FOUND
        tv = self.get_version_row(task_id, version)
        assert tv is not None
        if tv["status"] != "published":
            raise EngineError(
                TASK_VERSION_NOT_PUBLISHED,
                f"Task version {task_id}@{version} cannot accept new runs (status={tv['status']})",
                details=[{"task_id": task_id, "version": version, "status": tv["status"]}],
            )
        definition = raw["definition"]
        defn = parse_definition(definition)
        if trigger_type not in defn.effective_trigger_types():
            raise EngineError(
                TRIGGER_TYPE_NOT_ALLOWED,
                f"Task {task_id}@{version} does not allow trigger type '{trigger_type}'",
                details=[{"task_id": task_id, "version": version, "trigger_type": trigger_type,
                          "allowed_trigger_types": defn.effective_trigger_types()}],
            )
        return tv, defn
