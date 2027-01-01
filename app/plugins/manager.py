"""Plugin Manager: ZIP upload validation, installation, lifecycle & dependency protection.

State machine for plugin versions (spec 8.4 / 11.4):
    uploaded -> enabled -> disabled -> enabled
    uninstalled -> enabled (restores files from the cold backup instead of uploading again)
    uploaded/enabled/disabled/failed -> failed (load failure)
    enabled/disabled/uploaded/failed -> uninstalled -> enabled / deleted
"""
from __future__ import annotations

import hashlib
import io
import threading
from functools import wraps
from app.audit import record_audit
import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text
from app.plugins.pins import active_plugin_runs
from app.plugins.moves import PackageMoves
from app.dependencies import published_provider_task_refs

from app.core.config import ENGINE_API_VERSION, Settings
from app.core.errors import (
    INVALID_STATE,
    METHOD_CONFLICT,
    PLUGIN_DEPENDENCY_ACTIVE_RUN,
    PLUGIN_DEPENDENCY_TASK_REF,
    PLUGIN_INVALID_ZIP,
    PLUGIN_LOAD_FAILED,
    PLUGIN_MANIFEST_INVALID,
    PLUGIN_NOT_FOUND,
    PLUGIN_VERSION_EXISTS,
    EngineError,
)
from app.core.logging import get_logger
from app.core.utils import json_dumps, json_loads, new_id, now_ts, ts_to_iso
from app.plugins.backend import PackageRef, PluginKey, PluginExecutionBackend
from app.plugins.manifest import normalize_manifest, validate_manifest
from app.storage.database import DatabaseBackend

logger = get_logger("plugin")

ACTIVE_RUN_STATUSES = ("pending", "running", "waiting", "cancelling", "interrupted")


def _serialized_change(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._package_lock:
            return method(self, *args, **kwargs)
    return guarded


class PluginManager:
    _MISSING_FILES_ERROR = "plugin files are missing from the plugin directory"

    def __init__(self, db: DatabaseBackend, settings: Settings, registry: Any, backend: PluginExecutionBackend) -> None:
        self._package_lock = threading.RLock()
        self.moves = PackageMoves(db, settings.plugin_dir)
        self.db = db
        self.settings = settings
        self.registry = registry
        self.backend = backend
        registry.attach_plugin_provider(self)

    # ------------------------------------------------------------------
    # install-path resolution (portable across machines / operating systems)
    # ------------------------------------------------------------------
    def package_guard(self):
        return self._package_lock

    def _canonical_install_dir(self, plugin_id: str, version: str) -> Path:
        return Path(self.settings.plugin_dir).resolve() / plugin_id / version

    def _canonical_cold_dir(self, plugin_id: str, version: str) -> Path:
        return Path(self.settings.plugin_dir).resolve() / ".cold" / plugin_id / version

    def _resolve_version_dir(self, plugin_id: str, version: str, stored_path: Optional[str], *,
                             cold: bool = False) -> Optional[str]:
        """Return a valid local directory for plugin files, repairing stale paths.

        The database stores an absolute ``install_path``/``cold_path``, which becomes
        invalid when the workspace/data directory is copied to another machine or OS
        (for example a Windows path moved to macOS/Linux). Plugin files always live at
        ``<plugin_dir>/<plugin_id>/<version>`` (or ``<plugin_dir>/.cold/...``), so fall
        back to that canonical layout and persist the repaired value when found.
        """
        if stored_path and Path(stored_path).is_dir():
            return stored_path
        candidate = self._canonical_cold_dir(plugin_id, version) if cold else self._canonical_install_dir(plugin_id, version)
        if not candidate.is_dir():
            return stored_path
        if stored_path != str(candidate):
            column = "cold_path" if cold else "install_path"
            with self.db.transaction() as conn:
                conn.execute(
                    text(f"UPDATE plugin_versions SET {column}=:path, updated_at=:now"
                         " WHERE plugin_id=:pid AND version=:ver"),
                    {"path": str(candidate), "now": now_ts(), "pid": plugin_id, "ver": version},
                )
            logger.info("repaired plugin %s@%s %s: %s -> %s", plugin_id, version, column, stored_path, candidate)
        return str(candidate)

    def resolve_install_path(self, plugin_id: str, version: str, stored_path: Optional[str] = None) -> Optional[str]:
        if stored_path is None:
            row = self._get_version_row_or_none(plugin_id, version)
            stored_path = row.get("install_path") if row else None
        return self._resolve_version_dir(plugin_id, version, stored_path)

    # ------------------------------------------------------------------
    # runtime executor access (called by MethodRegistry)
    # ------------------------------------------------------------------
    def is_provider_loaded(self, plugin_id: str, version: str) -> bool:
        return bool(self.backend.get_methods(PluginKey(plugin_id, version)))

    def ensure_frozen_function(self, pin):
        pid, version = pin["provider_id"], pin["provider_version"]
        row = self._get_version_row(pid, version)
        manifest = json.loads(row["manifest_json"])
        if row["status"] not in ("enabled", "disabled") or not any(
                (f["function_id"], f["version"]) == (pin["function_id"], pin["version"])
                for f in manifest.get("functions", [])):
            raise EngineError(PLUGIN_LOAD_FAILED, "Frozen function is unavailable")
        path = self.resolve_install_path(pid, version, row.get("install_path"))
        if not path or not Path(path).is_dir():
            raise EngineError(PLUGIN_LOAD_FAILED, "Frozen function files are missing")
        self.backend.load(PackageRef(PluginKey(pid, version), path, manifest))

    def get_frozen_descriptor(self, plugin_id: str, version: str, method_id: str, method_version: str):
        key = PluginKey(plugin_id, version)
        row = self._get_version_row_or_none(plugin_id, version)
        if row is None:
            return None
        status = row["status"]
        if status in ("enabled", "disabled"):
            path = self._resolve_version_dir(plugin_id, version, row["install_path"])
        elif status == "uninstalled":
            if not self.settings.reload_uninstalled_for_recovery:
                return None
            if row["cold_path"]:
                path = self._resolve_version_dir(plugin_id, version, row["cold_path"], cold=True)
            else:
                path = self._resolve_version_dir(plugin_id, version, row["install_path"])
        else:
            return None
        if not path or not Path(path).is_dir():
            return None
        methods = self.backend.get_methods(key)
        if not methods:
            try:
                self.backend.load(PackageRef(key, str(path), json.loads(row["manifest_json"])))
                methods = self.backend.get_methods(key)
            except Exception:
                logger.warning("frozen provider load failed for %s@%s", plugin_id, version)
                return None
        return next((m for m in methods if (m.ref.method_id, m.ref.method_version)
                     == (method_id, method_version)), None)

    # ------------------------------------------------------------------
    # startup
    # ------------------------------------------------------------------
    def load_enabled_plugins(self) -> None:
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT * FROM plugin_versions WHERE status IN ('enabled', 'failed') ORDER BY plugin_id, version")
            ).fetchall()
        for row in rows:
            r = dict(row._mapping)
            pid, ver = r["plugin_id"], r["version"]
            if r["status"] == "failed":
                # Retry only failures caused by a stale absolute install path (e.g. DB copied across OS);
                # genuine load failures keep their recorded error.
                if (r.get("last_error") or "") != self._MISSING_FILES_ERROR:
                    continue
                stored = r.get("install_path")
                if stored and Path(stored).is_dir():
                    continue
                resolved = self._resolve_version_dir(pid, ver, stored)
                if not resolved or not Path(resolved).is_dir():
                    continue
                with self.db.transaction() as conn:
                    conn.execute(
                        text("UPDATE plugin_versions SET status='enabled', last_error=NULL, updated_at=:now"
                             " WHERE plugin_id=:pid AND version=:ver AND status='failed'"),
                        {"now": now_ts(), "pid": pid, "ver": ver},
                    )
                logger.info("recovered plugin %s@%s from stale install_path %s", pid, ver, stored)
                r["status"] = "enabled"
                r["install_path"] = resolved
            try:
                manifest = json.loads(r["manifest_json"])
                path = self.resolve_install_path(pid, ver, r.get("install_path"))
                if not path or not Path(path).is_dir():
                    raise EngineError(PLUGIN_LOAD_FAILED, self._MISSING_FILES_ERROR)
                self.backend.load(PackageRef(PluginKey(pid, ver), str(path), manifest))
                # make sure registry rows are available again
                self._ensure_method_rows(pid, ver, manifest, status="available")
            except EngineError as exc:
                logger.error("plugin %s@%s failed to load on startup: %s", pid, ver, exc.message)
                self.backend.unload(PluginKey(pid, ver))
                self._mark_failed(pid, ver, exc.message, expected_status="enabled")
            except Exception as exc:  # noqa: BLE001
                logger.exception("plugin %s@%s failed to load on startup", pid, ver)
                self.backend.unload(PluginKey(pid, ver))
                self._mark_failed(pid, ver, f"{type(exc).__name__}: {exc}", expected_status="enabled")

    def _ensure_method_rows(self, plugin_id: str, version: str, manifest: dict, *, status: str) -> None:
        now = now_ts()
        with self.db.transaction() as conn:
            for m in manifest.get("methods", []):
                existing = conn.execute(
                    text("SELECT id, provider_type, provider_id, provider_version FROM method_registry WHERE method_id=:mid AND version=:ver"),
                    {"mid": m["method_id"], "ver": m["version"]},
                ).fetchone()
                if existing is not None and (existing._mapping["provider_id"] != plugin_id or existing._mapping["provider_version"] != version):
                    continue
                if existing is not None:
                    conn.execute(
                        text("UPDATE method_registry SET status=:status, updated_at=:now WHERE method_id=:mid AND version=:ver"),
                        {"status": status, "now": now, "mid": m["method_id"], "ver": m["version"]},
                    )
                else:
                    self._insert_method_row(conn, plugin_id, version, m, status, now)

    # ------------------------------------------------------------------
    # upload
    # ------------------------------------------------------------------
    def _check_exports_tx(self, conn, plugin_id, version, manifest):
        existing = conn.execute(
            text("SELECT id FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"),
            {"pid": plugin_id, "ver": version},
        ).fetchone()
        if existing is not None:
            raise EngineError(PLUGIN_VERSION_EXISTS, f"plugin version {plugin_id}@{version} is already installed",
                              details=[{"plugin_id": plugin_id, "version": version}])
        conflicts = self.registry.find_method_conflicts(conn, manifest["methods"])
        other_rows = conn.execute(
            text("SELECT plugin_id, version, manifest_json FROM plugin_versions WHERE plugin_id != :pid OR version != :ver"),
            {"pid": plugin_id, "ver": version},
        ).fetchall()
        for r in other_rows:
            om = json_loads(r._mapping["manifest_json"], {})
            exports={(x["function_id"],x["version"]) for x in om.get("functions",[])}
            if any((x["function_id"],x["version"]) in exports for x in manifest.get("functions",[])):
                raise EngineError(METHOD_CONFLICT,"Function version already registered")
            for om_method in om.get("methods", []):
                for m in manifest["methods"]:
                    if om_method.get("method_id") == m["method_id"] and om_method.get("version") == m["version"]:
                        conflicts.append({
                            "method_id": m["method_id"], "version": m["version"],
                            "conflict_with": {"provider_type": "plugin", "provider_id": r._mapping["plugin_id"],
                                              "provider_version": r._mapping["version"]},
                        })
        if conflicts:
            raise EngineError(METHOD_CONFLICT, "method_id + version conflict with an already registered provider", details=conflicts)

    def upload_plugin(self, content: bytes, filename: str = "", *, actor="anonymous", request_id=None) -> dict:
        if not content:
            raise EngineError(PLUGIN_INVALID_ZIP, "uploaded file is empty")
        if len(content) > self.settings.max_plugin_zip_bytes:
            raise EngineError(PLUGIN_INVALID_ZIP, f"plugin ZIP exceeds maximum allowed size of {self.settings.max_plugin_zip_bytes} bytes")
        try:
            zf = zipfile.ZipFile(io.BytesIO(content))
        except (zipfile.BadZipFile, OSError) as exc:
            raise EngineError(PLUGIN_INVALID_ZIP, f"invalid ZIP archive: {exc}") from exc

        with zf:
            infos = zf.infolist()
            if len(infos) > self.settings.max_zip_entries:
                raise EngineError(PLUGIN_INVALID_ZIP, f"ZIP contains too many entries ({len(infos)} > {self.settings.max_zip_entries})")
            total_uncompressed = 0
            seen_names: set[str] = set()
            file_infos: list[tuple[zipfile.ZipInfo, str]] = []
            for info in infos:
                raw_name = info.filename
                if "\x00" in raw_name or "\\" in raw_name:
                    raise EngineError(PLUGIN_INVALID_ZIP, f"illegal path in ZIP: {raw_name!r}")
                if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
                    raise EngineError(PLUGIN_INVALID_ZIP, f"absolute path in ZIP is not allowed: {raw_name}")
                segments = raw_name.split("/")
                if any(seg in ("..", ".") for seg in segments):
                    raise EngineError(PLUGIN_INVALID_ZIP, f"path traversal detected in ZIP entry: {raw_name}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise EngineError(PLUGIN_INVALID_ZIP, f"symbolic links are not allowed in ZIP: {raw_name}")
                if info.flag_bits & 0x1:
                    raise EngineError(PLUGIN_INVALID_ZIP, "encrypted ZIP entries are not supported")
                total_uncompressed += info.file_size
                if total_uncompressed > self.settings.max_zip_uncompressed_bytes:
                    raise EngineError(PLUGIN_INVALID_ZIP, "ZIP uncompressed size exceeds the configured limit")
                if info.is_dir() or raw_name.endswith("/"):
                    continue
                norm = "/".join(s for s in segments if s)
                if not norm:
                    continue
                if norm in seen_names:
                    raise EngineError(PLUGIN_INVALID_ZIP, f"duplicate file in ZIP: {norm}")
                seen_names.add(norm)
                file_infos.append((info, norm))
            if not file_infos:
                raise EngineError(PLUGIN_INVALID_ZIP, "ZIP archive contains no files")
            bad = zf.testzip()
            if bad is not None:
                raise EngineError(PLUGIN_INVALID_ZIP, f"corrupted ZIP entry (CRC mismatch): {bad}")
            files = {norm for _, norm in file_infos}
            if "manifest.json" in files:
                prefix, manifest_entry = "", "manifest.json"
            else:
                tops = {norm.split("/", 1)[0] for norm in files}
                if len(tops) == 1:
                    top = next(iter(tops))
                    if f"{top}/manifest.json" in files:
                        prefix, manifest_entry = top + "/", f"{top}/manifest.json"
                    else:
                        raise EngineError(PLUGIN_MANIFEST_INVALID, "manifest.json not found at ZIP root or single top-level directory")
                else:
                    raise EngineError(PLUGIN_MANIFEST_INVALID, "manifest.json not found; ZIP must have a single plugin root directory containing manifest.json")
            try:
                manifest_raw = json.loads(zf.read(manifest_entry).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise EngineError(PLUGIN_MANIFEST_INVALID, f"manifest.json is not valid UTF-8 JSON: {exc}") from exc
            errors = validate_manifest(manifest_raw, ENGINE_API_VERSION)
            if errors:
                raise EngineError(PLUGIN_MANIFEST_INVALID, "plugin manifest is invalid", details=errors)
            manifest = normalize_manifest(manifest_raw)
            from app.assets import index_assets
            members = {n[len(prefix):]: info for info, n in file_infos}
            manifest["_asset_index"] = index_assets(manifest_raw.get("public_assets", []),
                lambda n: zf.read(members[n]) if n in members else None, self.settings)
            plugin_id = manifest["plugin_id"]
            version = manifest["version"]
            stripped_files = {norm[len(prefix):] for norm in files}
            # capability bundle resource validation (document 16)
            if "resources" in manifest_raw:
                from app.bundles import validate_resources_manifest
                file_data = [(norm[len(prefix):], zf.read(info.filename)) for info, norm in file_infos]
                validate_resources_manifest(manifest_raw, file_data)
            if "__init__.py" not in stripped_files:
                raise EngineError(PLUGIN_MANIFEST_INVALID, "plugin package is missing __init__.py")
            ep = manifest["entrypoint"]
            if ":" not in ep and ep not in stripped_files:
                raise EngineError(PLUGIN_MANIFEST_INVALID, f"plugin entrypoint file '{ep}' not found in ZIP")
            for m in manifest["methods"]:
                mod_path = m["entrypoint"].split(":", 1)[0].replace(".", "/")
                if f"{mod_path}.py" not in stripped_files and not any(f.startswith(mod_path + "/") for f in stripped_files):
                    raise EngineError(
                        PLUGIN_MANIFEST_INVALID,
                        f"method entrypoint module for {m['method_id']}@{m['version']} not found in ZIP: {mod_path}.py",
                        details=[{"method_id": m["method_id"], "entrypoint": m["entrypoint"]}],
                    )

            # extract safely to temp dir, then move into final controlled directory
            plugin_root = Path(self.settings.plugin_dir).resolve()
            tmp_dir = plugin_root / ".tmp" / uuid.uuid4().hex
            dest_dir = self._canonical_install_dir(plugin_id, version)
            try:
                tmp_dir.mkdir(parents=True, exist_ok=True)
                for info, norm in file_infos:
                    rel = norm[len(prefix):]
                    if not rel:
                        continue
                    target = (tmp_dir / rel).resolve()
                    if not str(target).startswith(str(tmp_dir.resolve())):
                        raise EngineError(PLUGIN_INVALID_ZIP, f"unsafe path after extraction: {norm}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "xb") as fh:
                        fh.write(zf.read(info))
            except EngineError:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
            except Exception as exc:  # noqa: BLE001
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise EngineError(PLUGIN_INVALID_ZIP, f"failed to extract plugin ZIP: {exc}") from exc

            manifest_digest = hashlib.sha256(json_dumps(manifest).encode("utf-8")).hexdigest()
            with self._package_lock:
                now = now_ts()
                try:
                    with self.moves.writer(tmp_dir, dest_dir, manifest_digest=manifest_digest) as conn:
                        self._check_exports_tx(conn, plugin_id, version, manifest)
                        self.db.upsert_plugin_tx(conn, {
                            "pid": plugin_id, "name": manifest["name"], "desc": manifest["description"], "now": now,
                        })
                        conn.execute(
                            text("INSERT INTO plugin_versions (id, plugin_id, version, status, manifest_json, install_path, cold_path, last_error, created_at, updated_at)"
                                 " VALUES (:id, :pid, :ver, 'uploaded', :manifest, :path, NULL, NULL, :now, :now)"),
                            {"id": new_id("plgv_"), "pid": plugin_id, "ver": version,
                             "manifest": json_dumps(manifest), "path": str(dest_dir), "now": now},
                        )
                        record_audit(conn, actor, request_id, "PLUGIN_UPLOAD", "plugin", plugin_id, version)
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
        logger.info("uploaded plugin %s@%s (%s)", plugin_id, version, filename)
        return self.get_plugin_version(plugin_id, version)

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def _get_version_row_or_none(self, plugin_id: str, version: str) -> Optional[dict]:
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT v.*, p.name AS plugin_name FROM plugin_versions v JOIN plugins p ON p.plugin_id = v.plugin_id"
                     " WHERE v.plugin_id=:pid AND v.version=:ver"),
                {"pid": plugin_id, "ver": version},
            ).fetchone()
        return dict(row._mapping) if row is not None else None

    def _get_version_row(self, plugin_id: str, version: str) -> dict:
        row = self._get_version_row_or_none(plugin_id, version)
        if row is None:
            raise EngineError(PLUGIN_NOT_FOUND, f"plugin {plugin_id}@{version} not found",
                              details=[{"plugin_id": plugin_id, "version": version}])
        return row

    def _summary_from_row(self, row: dict) -> dict:
        manifest = json_loads(row.get("manifest_json"), {}) or {}
        return {
            "plugin_id": row["plugin_id"],
            "name": row.get("plugin_name") or manifest.get("name") or row["plugin_id"],
            "version": row["version"],
            "description": manifest.get("description") or "",
            "status": row["status"],
            "method_count": len(manifest.get("methods") or []),
            "last_error": row.get("last_error"),
            "created_at": ts_to_iso(row.get("created_at")),
            "updated_at": ts_to_iso(row.get("updated_at")),
        }

    def list_plugins(self, *, page: int = 1, page_size: int = 20, status: Optional[str] = None, plugin_id: Optional[str] = None) -> dict:
        where = []
        params: dict[str, Any] = {}
        if status:
            where.append("v.status = :status")
            params["status"] = status
        if plugin_id:
            where.append("v.plugin_id = :pid")
            params["pid"] = plugin_id
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        base = " FROM plugin_versions v JOIN plugins p ON p.plugin_id = v.plugin_id" + clause
        with self.db.read() as conn:
            total = conn.execute(text("SELECT COUNT(*) AS c" + base), params).fetchone()._mapping["c"]
            rows = conn.execute(
                text("SELECT v.*, p.name AS plugin_name" + base + " ORDER BY v.plugin_id, v.created_at, v.version LIMIT :limit OFFSET :offset"),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [self._summary_from_row(dict(r._mapping)) for r in rows]}

    def get_plugin(self, plugin_id: str) -> dict:
        with self.db.read() as conn:
            prow = conn.execute(text("SELECT * FROM plugins WHERE plugin_id=:pid"), {"pid": plugin_id}).fetchone()
            if prow is None:
                raise EngineError(PLUGIN_NOT_FOUND, f"plugin '{plugin_id}' not found", details=[{"plugin_id": plugin_id}])
            rows = conn.execute(
                text("SELECT v.*, p.name AS plugin_name FROM plugin_versions v JOIN plugins p ON p.plugin_id = v.plugin_id"
                     " WHERE v.plugin_id=:pid ORDER BY v.created_at, v.version"),
                {"pid": plugin_id},
            ).fetchall()
        p = dict(prow._mapping)
        return {
            "plugin_id": p["plugin_id"],
            "name": p["name"],
            "description": p.get("description") or "",
            "created_at": ts_to_iso(p.get("created_at")),
            "updated_at": ts_to_iso(p.get("updated_at")),
            "versions": [self._summary_from_row(dict(r._mapping)) for r in rows],
        }

    def get_plugin_version(self, plugin_id: str, version: str) -> dict:
        row = self._get_version_row(plugin_id, version)
        manifest = json_loads(row["manifest_json"], {}) or {}
        with self.db.read() as conn:
            method_rows = conn.execute(
                text("SELECT * FROM method_registry WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                {"pid": plugin_id, "ver": version},
            ).fetchall()
        reg_by_key = {(r._mapping["method_id"], r._mapping["version"]): dict(r._mapping) for r in method_rows}
        methods = []
        for m in manifest.get("methods", []):
            reg = reg_by_key.get((m["method_id"], m["version"]))
            methods.append({
                "method_id": m["method_id"],
                "name": m.get("name") or m["method_id"],
                "version": m["version"],
                "entrypoint": m["entrypoint"],
                "description": m.get("description") or "",
                "timeout": m.get("timeout", 30.0),
                "retry_policy": m.get("retry_policy", {"max_attempts": 1, "delay_seconds": 0}),
                "idempotency": m.get("idempotency") or "none",
                "side_effect": bool(m.get("side_effect", False)),
                "input_schema": m.get("input_schema") or {},
                "output_schema": m.get("output_schema") or {},
                "registry_status": reg["status"] if reg else "not_registered",
            })
        out = self._summary_from_row(row)
        out.update({
            "engine_api_version": manifest.get("engine_api_version"),
            "entrypoint": manifest.get("entrypoint"),
            "install_path": row.get("install_path"),
            "cold_path": row.get("cold_path"),
            "public_assets": manifest.get("_asset_index", {}),
            "methods": methods,
        })
        return out

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def _mark_failed(self, plugin_id: str, version: str, error_message: str, expected_status: Optional[str] = None) -> None:
        now = now_ts()
        with self.db.transaction() as conn:
            if expected_status:
                updated = conn.execute(
                    text("UPDATE plugin_versions SET status='failed', last_error=:err, updated_at=:now"
                         " WHERE plugin_id=:pid AND version=:ver AND status=:st"),
                    {"err": error_message, "now": now, "pid": plugin_id, "ver": version, "st": expected_status},
                )
                if updated.rowcount:
                    conn.execute(
                        text("UPDATE method_registry SET status='disabled', updated_at=:now"
                             " WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                        {"now": now, "pid": plugin_id, "ver": version},
                    )
            else:
                conn.execute(
                    text("UPDATE plugin_versions SET status='failed', last_error=:err, updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                    {"err": error_message, "now": now, "pid": plugin_id, "ver": version},
                )

    def _insert_method_row(self, conn, plugin_id: str, plugin_version: str, m: dict, status: str, now: float) -> None:
        conn.execute(
            text("INSERT INTO method_registry (id, method_id, version, name, description, input_schema_json, output_schema_json,"
                 " timeout, retry_policy_json, idempotency, side_effect, provider_type, provider_id, provider_version, status,"
                 " created_at, updated_at)"
                 " VALUES (:id, :mid, :ver, :name, :desc, :ins, :outs, :timeout, :retry, :idem, :side, 'plugin', :pid, :pver,"
                 " :status, :now, :now)"),
            {
                "id": new_id("mth_"), "mid": m["method_id"], "ver": m["version"],
                "name": m.get("name") or m["method_id"], "desc": m.get("description") or "",
                "ins": json_dumps(m.get("input_schema") or {}), "outs": json_dumps(m.get("output_schema") or {}),
                "timeout": float(m.get("timeout") or 30.0),
                "retry": json_dumps(m.get("retry_policy") or {"max_attempts": 1, "delay_seconds": 0}),
                "idem": m.get("idempotency") or "none", "side": 1 if m.get("side_effect") else 0,
                "pid": plugin_id, "pver": plugin_version, "status": status, "now": now,
            },
        )

    def _restore_uninstalled_package(self, plugin_id: str, version: str, row: dict) -> str:
        cold_path = self._resolve_version_dir(plugin_id, version, row.get("cold_path"), cold=True)
        if not cold_path or not Path(cold_path).is_dir():
            raise EngineError(
                PLUGIN_LOAD_FAILED,
                f"plugin {plugin_id}@{version} cold backup is missing from the plugin directory",
                details=[{"plugin_id": plugin_id, "version": version}],
            )
        install_dir = self._canonical_install_dir(plugin_id, version)
        now = now_ts()
        with self.moves.writer(Path(cold_path), install_dir) as conn:
            current = conn.execute(
                text("SELECT status FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"),
                {"pid": plugin_id, "ver": version},
            ).fetchone()
            if current is None:
                raise EngineError(PLUGIN_NOT_FOUND, f"plugin {plugin_id}@{version} not found",
                                  details=[{"plugin_id": plugin_id, "version": version}])
            if current._mapping["status"] != "uninstalled":
                raise EngineError(
                    INVALID_STATE,
                    f"plugin version {plugin_id}@{version} in status '{current._mapping['status']}' cannot be restored",
                    details=[{"plugin_id": plugin_id, "version": version, "status": current._mapping["status"]}],
                )
            conn.execute(
                text("UPDATE plugin_versions SET status='uploaded', install_path=:install, cold_path=NULL,"
                     " last_error=NULL, updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                {"install": str(install_dir), "now": now, "pid": plugin_id, "ver": version},
            )
        logger.info("restored plugin %s@%s from cold backup", plugin_id, version)
        return str(install_dir)

    def enable_plugin(self, plugin_id: str, version: str, *, actor="anonymous", request_id=None) -> dict:
        row = self._get_version_row(plugin_id, version)
        status = row["status"]
        if status == "enabled":
            return self.get_plugin_version(plugin_id, version)
        if status not in ("uploaded", "disabled", "failed", "uninstalled"):
            raise EngineError(INVALID_STATE, f"plugin version {plugin_id}@{version} in status '{status}' cannot be enabled",
                              details=[{"plugin_id": plugin_id, "version": version, "status": status}])
        manifest = json_loads(row["manifest_json"], {}) or {}
        if status == "uninstalled":
            install_path = self._restore_uninstalled_package(plugin_id, version, row)
            status = "uploaded"
            row["install_path"] = install_path
            row["cold_path"] = None
        else:
            install_path = self.resolve_install_path(plugin_id, version, row.get("install_path"))
        key = PluginKey(plugin_id, version)
        previous = self.backend.get_methods(key)
        try:
            if not install_path or not Path(install_path).is_dir():
                raise EngineError(PLUGIN_LOAD_FAILED, self._MISSING_FILES_ERROR)
            self.backend.load(PackageRef(key, install_path, manifest))
            manifest_keys = {(m["method_id"], m["version"]) for m in manifest.get("methods", [])}
            if {(m.ref.method_id, m.ref.method_version) for m in self.backend.get_methods(key)} != manifest_keys:
                raise EngineError(PLUGIN_LOAD_FAILED, "loaded methods do not match manifest declarations")
        except EngineError as exc:
            if not previous:
                self.backend.unload(key)
            self._mark_failed(plugin_id, version, exc.message, expected_status=status)
            raise

        conflicts: list[dict] = []
        now = now_ts()
        try:
            with self.db.transaction() as conn:
                current = conn.execute(text(
                    "SELECT status FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"
                ), {"pid": plugin_id, "ver": version}).scalar()
                if current == "enabled":
                    return self.get_plugin_version(plugin_id, version)
                if current != status:
                    raise EngineError(INVALID_STATE, "Plugin state changed while enabling")
                conflicts = self.registry.find_method_conflicts(
                    conn, manifest.get("methods", []), exclude_provider=(plugin_id, version)
                )
                if conflicts:
                    conn.execute(
                        text("UPDATE plugin_versions SET status='failed', last_error=:err, updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                        {"err": "method conflict: " + ", ".join(f"{c['method_id']}@{c['version']}" for c in conflicts), "now": now,
                         "pid": plugin_id, "ver": version},
                    )
                    conn.execute(
                        text("UPDATE method_registry SET status='disabled', updated_at=:now WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                        {"now": now, "pid": plugin_id, "ver": version},
                    )
                else:
                    for m in manifest.get("methods", []):
                        existing = conn.execute(
                            text("SELECT id FROM method_registry WHERE method_id=:mid AND version=:ver"),
                            {"mid": m["method_id"], "ver": m["version"]},
                        ).fetchone()
                        if existing is not None:
                            conn.execute(
                                text("UPDATE method_registry SET name=:name, description=:desc, input_schema_json=:ins, output_schema_json=:outs,"
                                     " timeout=:timeout, retry_policy_json=:retry, idempotency=:idem, side_effect=:side, status='available',"
                                     " updated_at=:now WHERE method_id=:mid AND version=:ver"),
                                {
                                    "name": m.get("name") or m["method_id"], "desc": m.get("description") or "",
                                    "ins": json_dumps(m.get("input_schema") or {}), "outs": json_dumps(m.get("output_schema") or {}),
                                    "timeout": float(m.get("timeout") or 30.0),
                                    "retry": json_dumps(m.get("retry_policy") or {"max_attempts": 1, "delay_seconds": 0}),
                                    "idem": m.get("idempotency") or "none", "side": 1 if m.get("side_effect") else 0,
                                    "now": now, "mid": m["method_id"], "ver": m["version"],
                                },
                            )
                        else:
                            self._insert_method_row(conn, plugin_id, version, m, "available", now)
                    conn.execute(
                        text("UPDATE plugin_versions SET status='enabled', last_error=NULL, updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                        {"now": now, "pid": plugin_id, "ver": version},
                    )
                    record_audit(conn, actor, request_id, "PLUGIN_ENABLE", "plugin", plugin_id, version)
            if conflicts:
                raise EngineError(METHOD_CONFLICT, f"cannot enable plugin {plugin_id}@{version}: method conflict", details=conflicts)
        except BaseException:
            if not previous:
                self.backend.unload(key)
            raise
        logger.info("enabled plugin %s@%s", plugin_id, version)
        return self.get_plugin_version(plugin_id, version)

    @_serialized_change
    def disable_plugin(self, plugin_id: str, version: str, *, actor="anonymous", request_id=None) -> dict:
        row = self._get_version_row(plugin_id, version)
        if row["status"] == "disabled":
            return self.get_plugin_version(plugin_id, version)
        if row["status"] != "enabled":
            raise EngineError(INVALID_STATE, f"plugin version {plugin_id}@{version} in status '{row['status']}' cannot be disabled",
                              details=[{"plugin_id": plugin_id, "version": version, "status": row["status"]}])
        now = now_ts()
        with self.db.transaction() as conn:
            conn.execute(
                text("UPDATE plugin_versions SET status='disabled', updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                {"now": now, "pid": plugin_id, "ver": version},
            )
            conn.execute(
                text("UPDATE method_registry SET status='disabled', updated_at=:now WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                {"now": now, "pid": plugin_id, "ver": version},
            )
            record_audit(conn, actor, request_id, "PLUGIN_DISABLE", "plugin", plugin_id, version)
        logger.info("disabled plugin %s@%s", plugin_id, version)
        return self.get_plugin_version(plugin_id, version)

    def _guard_import(self,plugin_id,version):
        with self.db.read() as conn:
            pending=conn.scalar(text("SELECT 1 FROM bundle_operations o JOIN bundle_plans p ON p.plan_id=o.plan_id WHERE p.plugin_id=:pid AND p.plugin_version=:ver AND o.phase IN ('PREPARED','RECOVERY_REQUIRED')"),dict(pid=plugin_id,ver=version))
        if pending:
            raise EngineError(INVALID_STATE,"Pending bundle operation requires this package")

    @_serialized_change
    def uninstall_plugin(self, plugin_id: str, version: str, *, actor="anonymous", request_id=None) -> dict:
        self._guard_import(plugin_id,version)
        row = self._get_version_row(plugin_id, version)
        status = row["status"]
        if status == "uninstalled":
            return self.get_plugin_version(plugin_id, version)
        if status not in ("enabled", "disabled", "uploaded", "failed"):
            raise EngineError(INVALID_STATE, f"plugin version {plugin_id}@{version} in status '{status}' cannot be uninstalled",
                              details=[{"plugin_id": plugin_id, "version": version, "status": status}])
        with self.db.read() as conn:
            active = active_plugin_runs(conn, plugin_id, version)
        if active:
            raise EngineError(PLUGIN_DEPENDENCY_ACTIVE_RUN,
                              f"plugin {plugin_id}@{version} is still required by active or recoverable runs",
                              details=[{"plugin_id": plugin_id, "version": version, "run_ids": active}])
        cold_dir = self._canonical_cold_dir(plugin_id, version)
        install_path = self._resolve_version_dir(plugin_id, version, row.get("install_path"))
        source = Path(install_path) if install_path and Path(install_path).is_dir() else None
        if source and source.absolute() != self._canonical_install_dir(plugin_id, version).absolute():
            raise EngineError(INVALID_STATE, "Unexpected installation directory")
        cold_path = str(cold_dir) if source else None
        with self.moves.writer(source, cold_dir) as conn:
            if active_plugin_runs(conn, plugin_id, version):
                raise EngineError(PLUGIN_DEPENDENCY_ACTIVE_RUN, "Plugin is in use")
            now = now_ts()
            conn.execute(
                text("UPDATE plugin_versions SET status='uninstalled', install_path=NULL, cold_path=:cold, updated_at=:now WHERE plugin_id=:pid AND version=:ver"),
                {"cold": cold_path or row.get("cold_path"), "now": now, "pid": plugin_id, "ver": version},
            )
            conn.execute(
                text("UPDATE method_registry SET status='disabled', updated_at=:now WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                {"now": now, "pid": plugin_id, "ver": version},
            )
            record_audit(conn, actor, request_id, "PLUGIN_UNINSTALL", "plugin", plugin_id, version)
        self.backend.unload(PluginKey(plugin_id, version))
        logger.info("uninstalled plugin %s@%s", plugin_id, version)
        return self.get_plugin_version(plugin_id, version)

    @_serialized_change
    def delete_plugin_version(self, plugin_id: str, version: str, *, actor="anonymous", request_id=None) -> dict:
        self._guard_import(plugin_id,version)
        row = self._get_version_row_or_none(plugin_id, version)
        if row is None:
            raise EngineError(PLUGIN_NOT_FOUND, f"plugin {plugin_id}@{version} not found",
                              details=[{"plugin_id": plugin_id, "version": version}])
        with self.db.read() as conn:
            active = active_plugin_runs(conn, plugin_id, version)
            task_refs_rows = published_provider_task_refs(conn, "plugin", plugin_id, version)
        if active:
            raise EngineError(PLUGIN_DEPENDENCY_ACTIVE_RUN,
                              f"plugin {plugin_id}@{version} is still required by active or recoverable runs",
                              details=[{"plugin_id": plugin_id, "version": version, "run_ids": active}])
        if task_refs_rows:
            refs = [
                {"task_id": r["task_id"], "task_version": r["task_version"], "status": r["status"],
                 "method_id": r["method_id"], "method_version": r["method_version"],
                 "kind": r["dependency"].kind, "identifier": r["dependency"].identifier}
                for r in task_refs_rows
            ]
            raise EngineError(PLUGIN_DEPENDENCY_TASK_REF,
                              f"plugin {plugin_id}@{version} is still referenced by published or deprecated Task versions",
                              details=refs)
        now = now_ts()
        cold = row["status"] == "uninstalled"
        path = self._canonical_cold_dir(plugin_id, version) if cold else self._canonical_install_dir(plugin_id, version)
        stored = row.get("cold_path" if cold else "install_path")
        if path.exists() and (not stored or Path(stored).absolute() != path.absolute()):
            raise EngineError(INVALID_STATE, "Package directory ownership mismatch")
        trash = Path(self.settings.plugin_dir).resolve() / ".trash" / uuid.uuid4().hex
        with self.moves.writer(path if path.is_dir() else None, trash) as conn:
            if published_provider_task_refs(conn, "plugin", plugin_id, version):
                raise EngineError(PLUGIN_DEPENDENCY_TASK_REF, "Plugin is referenced by a task")
            if active_plugin_runs(conn, plugin_id, version):
                raise EngineError(PLUGIN_DEPENDENCY_ACTIVE_RUN, "Plugin is in use")
            conn.execute(
                text("DELETE FROM method_registry WHERE provider_type='plugin' AND provider_id=:pid AND provider_version=:ver"),
                {"pid": plugin_id, "ver": version},
            )
            conn.execute(
                text("DELETE FROM plugin_versions WHERE plugin_id=:pid AND version=:ver"),
                {"pid": plugin_id, "ver": version},
            )
            remaining = conn.execute(text("SELECT COUNT(*) AS c FROM plugin_versions WHERE plugin_id=:pid"), {"pid": plugin_id}).fetchone()._mapping["c"]
            if remaining == 0:
                conn.execute(text("DELETE FROM plugins WHERE plugin_id=:pid"), {"pid": plugin_id})
            record_audit(conn, actor, request_id, "PLUGIN_DELETE", "plugin", plugin_id, version)
        self.backend.unload(PluginKey(plugin_id, version))
        logger.info("deleted plugin version %s@%s", plugin_id, version)
        return {"plugin_id": plugin_id, "version": version, "deleted": True, "deleted_at": ts_to_iso(now)}
