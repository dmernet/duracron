"""Artifact store (document 07).

Binary content lives under ``<data_dir>/artifacts/<artifact_id>``; only metadata
lives in SQLite. Artifacts are immutable, TTL-governed, and addressed by id.
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.errors import (
    ARTIFACT_EXPIRED,
    ARTIFACT_INVALID,
    ARTIFACT_NOT_FOUND,
    ARTIFACT_TOO_LARGE,
    EngineError,
)
from app.core.logging import get_logger
from app.core.utils import now_ts, ts_to_iso
from app.references import ARTIFACT_ID_RE
from app.storage.database import DatabaseBackend

logger = get_logger("artifacts")

DEFAULT_CONTENT_TYPE = "application/octet-stream"


def _new_artifact_id() -> str:
    return "art_" + uuid.uuid4().hex


def _descriptor(m: dict) -> dict:
    return {
        "artifact_id": m["artifact_id"],
        "name": m["name"],
        "content_type": m["content_type"],
        "size_bytes": m["size_bytes"],
        "sha256": m["sha256"],
        "expires_at": ts_to_iso(m.get("expires_at")),
    }


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not (1 <= len(name) <= 255):
        raise EngineError(ARTIFACT_INVALID, "artifact name must be 1-255 characters",
                          details=[{"field": "name"}])
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise EngineError(ARTIFACT_INVALID, "artifact name contains control characters",
                          details=[{"field": "name"}])
    return name


def _validate_content_type(content_type: Any) -> str:
    if not isinstance(content_type, str) or not (1 <= len(content_type) <= 255):
        raise EngineError(ARTIFACT_INVALID, "content_type must be 1-255 characters",
                          details=[{"field": "content_type"}])
    return content_type


class ArtifactService:
    def __init__(self, db: DatabaseBackend, settings: Any) -> None:
        self.db = db
        self.settings = settings
        self._dir = settings.artifacts_dir

    def ensure_dir(self) -> None:
        os.makedirs(self._dir, exist_ok=True)

    def _file_path(self, artifact_id: str) -> str:
        return os.path.join(self._dir, artifact_id)

    def remove_file(self, artifact_id: str) -> None:
        try:
            os.remove(self._file_path(artifact_id))
        except FileNotFoundError:
            pass

    @staticmethod
    def _queue_unlink_tx(conn, artifact_id):
        conn.execute(text("INSERT INTO artifact_unlinks(artifact_id,created_at) VALUES (:id,:now)"
                          " ON CONFLICT(artifact_id) DO NOTHING"), {"id": artifact_id, "now": now_ts()})

    def _unlink_pending(self, artifact_id):
        if not ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise EngineError(ARTIFACT_INVALID, "Invalid stored artifact identity")
        self.remove_file(artifact_id)
        with self.db.transaction() as conn:
            conn.execute(text("DELETE FROM artifact_unlinks WHERE artifact_id=:id"), {"id": artifact_id})

    def purge_expired(self, artifact_id: str) -> None:
        with self.db.transaction() as conn:
            removed = conn.execute(text("DELETE FROM artifacts WHERE artifact_id=:id AND expires_at<=:now"),
                                   {"id": artifact_id, "now": now_ts()})
            if not removed.rowcount:
                return
            self._queue_unlink_tx(conn, artifact_id)
        self._unlink_pending(artifact_id)

    # ------------------------------------------------------------------
    # store / read
    # ------------------------------------------------------------------
    def store(self, name: Any, data: Any, content_type: str = DEFAULT_CONTENT_TYPE, *,
              run_id: Optional[str] = None, node_id: Optional[str] = None,
              created_by: Optional[str] = None, ttl_seconds: Optional[int] = None) -> dict:
        name = _validate_name(name)
        content_type = _validate_content_type(content_type)
        if not isinstance(data, (bytes, bytearray)):
            raise EngineError(ARTIFACT_INVALID, "artifact data must be bytes", details=[{"field": "data"}])
        data = bytes(data)
        max_bytes = int(self.settings.artifact_max_bytes)
        if len(data) > max_bytes:
            raise EngineError(ARTIFACT_TOO_LARGE, f"Artifact exceeds {max_bytes} bytes",
                              details=[{"size_bytes": len(data), "limit": max_bytes}])
        self.ensure_dir()
        artifact_id = _new_artifact_id()
        digest = hashlib.sha256(data).hexdigest()
        now = now_ts()
        ttl = int(ttl_seconds) if ttl_seconds is not None else int(self.settings.artifact_ttl_seconds)
        expires_at = now + ttl
        tmp_path = self._file_path(artifact_id + ".tmp")
        final_path = self._file_path(artifact_id)
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        return self._publish(artifact_id,name,content_type,len(data),digest,expires_at,run_id,node_id,created_by,now)

    def open_reader(self,run_id,artifact_id):
        meta=self.get_meta(artifact_id)
        if not run_id or meta["run_id"]!=run_id:
            raise EngineError(ARTIFACT_NOT_FOUND,"Unavailable artifact")
        return open(self._file_path(artifact_id),"rb")

    def stage(self,run_id,node_id,name,content_type):
        return StagedArtifact(self,run_id,node_id,_validate_name(name),_validate_content_type(content_type))

    def _publish(self,artifact_id,name,content_type,size,digest,expires_at,run_id,node_id,created_by,now, *, verify_run=False):
        tmp_path=self._file_path(artifact_id+".tmp")
        final_path=self._file_path(artifact_id)
        os.replace(tmp_path, final_path)
        try:
            with self.db.transaction() as conn:
                if verify_run and run_id and not conn.scalar(text("SELECT 1 FROM runs WHERE run_id=:rid"), {"rid": run_id}):
                    raise EngineError(ARTIFACT_INVALID, "Unknown run_id", details=[{"field": "run_id"}])
                conn.execute(
                    text(
                        "INSERT INTO artifacts (artifact_id, name, content_type, size_bytes, sha256,"
                        " storage_relpath, run_id, node_id, expires_at, created_by, created_at)"
                        " VALUES (:id, :name, :ct, :size, :sha, :rel, :rid, :nid, :exp, :by, :now)"
                    ),
                    {"id": artifact_id, "name": name, "ct": content_type, "size": size,
                     "sha": digest, "rel": artifact_id, "rid": run_id, "nid": node_id,
                     "exp": expires_at, "by": created_by, "now": now},
                )
        except Exception:
            try:
                os.remove(final_path)
            except OSError:
                pass
            raise
        return _descriptor({
            "artifact_id": artifact_id, "name": name, "content_type": content_type,
            "size_bytes": size, "sha256": digest, "expires_at": expires_at,
        })

    def _get_row(self, conn: Any, artifact_id: str) -> Optional[dict]:
        row = conn.execute(text("SELECT * FROM artifacts WHERE artifact_id=:id"), {"id": artifact_id}).fetchone()
        return dict(row._mapping) if row is not None else None

    def _require_live(self, conn: Any, artifact_id: str) -> dict:
        row = self._get_row(conn, artifact_id)
        if row is None:
            raise EngineError(ARTIFACT_NOT_FOUND, f"Artifact not found: {artifact_id}",
                              details=[{"artifact_id": artifact_id}])
        if float(row["expires_at"]) <= now_ts():
            raise EngineError(ARTIFACT_EXPIRED, f"Artifact expired: {artifact_id}",
                              details=[{"artifact_id": artifact_id}])
        return row

    def read(self, artifact_id: str) -> bytes:
        with self.db.read() as conn:
            row = self._require_live(conn, artifact_id)
        path = self._file_path(artifact_id)
        if not os.path.isfile(path):
            logger.error("artifact %s metadata exists but file is missing", artifact_id)
            raise EngineError(ARTIFACT_NOT_FOUND, f"Artifact not found: {artifact_id}",
                              details=[{"artifact_id": artifact_id}])
        with open(path, "rb") as fh:
            return fh.read()

    def descriptor(self, artifact_id: str) -> dict:
        with self.db.read() as conn:
            return _descriptor(self._require_live(conn, artifact_id))

    def resolve_artifact_reference(self, artifact_id: str) -> dict:
        """Descriptor resolution for a ``$artifact`` reference (business errors)."""
        return self.descriptor(artifact_id)

    def artifact_exists(self, artifact_id: str) -> bool:
        with self.db.read() as conn:
            row = self._get_row(conn, artifact_id)
            return row is not None and float(row["expires_at"]) > now_ts()

    def get_meta(self, artifact_id: str) -> dict:
        with self.db.read() as conn:
            m = self._require_live(conn, artifact_id)
        return {
            "artifact_id": m["artifact_id"], "name": m["name"], "content_type": m["content_type"],
            "size_bytes": m["size_bytes"], "sha256": m["sha256"], "run_id": m.get("run_id"),
            "node_id": m.get("node_id"), "expires_at": ts_to_iso(m.get("expires_at")),
            "created_at": ts_to_iso(m.get("created_at")),
        }

    def list_artifacts(self, *, page: int = 1, page_size: int = 20, run_id: Optional[str] = None) -> dict:
        where = []
        params: dict[str, Any] = {}
        if run_id:
            where.append("run_id = :run_id")
            params["run_id"] = run_id
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            total = conn.execute(text(f"SELECT COUNT(*) AS c FROM artifacts{clause}"), params).fetchone()._mapping["c"]
            rows = conn.execute(
                text(
                    f"SELECT * FROM artifacts{clause} ORDER BY created_at DESC, artifact_id ASC"
                    " LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [self.get_meta(dict(r._mapping)["artifact_id"]) for r in rows]}

    def delete_artifact(self, artifact_id: str, *, actor: str = "anonymous",
                        request_id: Optional[str] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_row(conn, artifact_id)
            if row is None:
                raise EngineError(ARTIFACT_NOT_FOUND, f"Artifact not found: {artifact_id}",
                                  details=[{"artifact_id": artifact_id}])
            conn.execute(text("DELETE FROM artifacts WHERE artifact_id=:id"), {"id": artifact_id})
            self._queue_unlink_tx(conn, artifact_id)
            record_audit(conn, actor, request_id, "ARTIFACT_DELETE", "artifact", artifact_id)
        try:
            self._unlink_pending(artifact_id)
        except OSError:
            logger.exception("Cannot remove artifact %s", artifact_id)
        return {"artifact_id": artifact_id, "deleted": True}

    def sweep(self) -> int:
        """Delete expired artifacts (rows + files). Returns number removed."""
        now = now_ts()
        with self.db.read() as conn:
            pending = conn.scalars(text(
                "SELECT artifact_id FROM artifact_unlinks ORDER BY created_at LIMIT 100")).all()
            rows = conn.execute(
                text("SELECT artifact_id FROM artifacts WHERE expires_at <= :now ORDER BY expires_at LIMIT 100"), {"now": now}
            ).fetchall()
        removed = 0
        for artifact_id in pending:
            try:
                self._unlink_pending(artifact_id)
                removed += 1
            except OSError:
                logger.exception("Cannot remove artifact %s", artifact_id)
        for r in rows:
            artifact_id = r._mapping["artifact_id"]
            try:
                self.purge_expired(artifact_id)
                removed += 1
            except Exception:  # noqa: BLE001
                logger.exception("artifact sweep failed for %s", artifact_id)
        return removed


class StagedArtifact:
    def __init__(self, service, run, node, name, mime):
        self.service, self.run, self.node, self.name, self.mime = service, run, node, name, mime
        self.id = _new_artifact_id()
        self.path = service._file_path(self.id + ".tmp")
        self.file = open(self.path, "xb")
        self.hash = hashlib.sha256()

    def write(self, data):
        if self.file.tell() + len(data) > self.service.settings.artifact_max_bytes:
            raise EngineError(ARTIFACT_TOO_LARGE, "Artifact limit exceeded")
        self.file.write(data)
        self.hash.update(data)

    def abort(self):
        self.file.close()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass

    def finish(self, *, ttl_seconds=None, actor=None, verify_run=False):
        size = self.file.tell()
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()
        now = now_ts()
        return self.service._publish(
            self.id,
            self.name,
            self.mime,
            size,
            self.hash.hexdigest(),
            now + (ttl_seconds or self.service.settings.artifact_ttl_seconds),
            self.run,
            self.node,
            actor,
            now, verify_run=verify_run,
        )


class AttemptArtifacts:
    """Bind transfer handles to the lifetime of a single fenced Method invocation."""

    def __init__(self, service, run, node, cancelled):
        from threading import RLock

        self._service, self._run, self._node = service, run, node
        self._cancelled = cancelled
        self._closed = False
        self._cleanup = []
        self._lock = RLock()

    def check(self):
        from app.methods.base import MethodCancelled

        if self._closed or self._cancelled():
            raise MethodCancelled()

    def reader(self, aid):
        with self._lock:
            self.check()
            file = self._service.open_reader(self._run, aid)
            self._cleanup.append(file.close)
            return TransferReader(file, self.check)

    def stage(self, name, mime):
        from types import SimpleNamespace

        with self._lock:
            self.check()
            output = self._service.stage(self._run, self._node, name, mime)
            self._cleanup.append(output.abort)

        def invoke(method, *args):
            with self._lock:
                self.check()
                return method(*args)

        return SimpleNamespace(
            write=lambda data: invoke(output.write, data),
            finish=lambda: invoke(output.finish),
            abort=output.abort,
        )

    def close(self):
        with self._lock:
            self._closed = True
            for close in self._cleanup:
                close()
            self._cleanup.clear()


class TransferReader:
    def __init__(self, file, check):
        self._file, self._check = file, check

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._file.close()

    def seek(self, offset, whence=0):
        self._check()
        return self._file.seek(offset, whence)

    def tell(self):
        self._check()
        return self._file.tell()

    def read(self, size=65536):
        self._check()
        return self._file.read(min(size, 65536) if size >= 0 else 65536)
