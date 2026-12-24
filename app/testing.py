"""Test runner for the debug console (discovery, execution, and history)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text

from app.core.logging import get_logger
from app.core.utils import now_ts, ts_to_iso
from app.storage.database import DatabaseBackend

logger = get_logger("testing")

REPO_ROOT = Path(__file__).resolve().parent.parent
_NODEID_RE = re.compile(r"^(.+?)::(.+)$")


class TestRunner:
    def __init__(self, db: DatabaseBackend, settings: Any) -> None:
        self.db = db
        self.settings = settings
        self._lock = threading.Lock()

    def _pytest_env(self) -> tuple[dict, str]:
        env = dict(os.environ)
        import tempfile
        tmp = tempfile.mkdtemp(prefix="duracron_test_")
        env["ENGINE_DATA_DIR"] = os.path.join(tmp, "data")
        env["ENGINE_PLUGIN_DIR"] = os.path.join(tmp, "plugins")
        env["ENGINE_LOG_LEVEL"] = "WARNING"
        env["ENGINE_ADMIN_TOKEN"] = ""
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("ENGINE_SECRET_KEY", None)
        return env, tmp

    def discover(self) -> list[dict]:
        """Return test descriptors (file_path, test_id, name) from pytest collection."""
        items, _error = self._discover()
        return items

    def _discover(self) -> tuple[list[dict], Optional[str]]:
        env, tmp = self._pytest_env()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-header",
                 "-p", "no:cacheprovider", "-o", "addopts=", f"--basetemp={os.path.join(tmp, 'pytest')}"],
                cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=120,
            )
        except subprocess.TimeoutExpired:
            message = "test discovery timed out after 120s"
            logger.warning("%s", message)
            return [], message
        if proc.returncode not in (0, 5):
            detail = (proc.stderr or proc.stdout or "").strip()[-4000:] or f"pytest exited with code {proc.returncode}"
            logger.warning("test discovery failed (rc=%s): %s", proc.returncode, detail)
            return [], detail
        items: list[dict] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            m = _NODEID_RE.match(line)
            if not m:
                continue
            file_path = m.group(1)
            name = m.group(2)
            items.append({
                "test_id": line,
                "file_path": file_path,
                "test_name": name,
            })
        # attach latest run status
        latest = self._latest_status_map()
        for it in items:
            it["last_status"] = latest.get(it["test_id"])
        return items, None

    def _latest_status_map(self) -> dict[str, Optional[str]]:
        out: dict[str, Optional[str]] = {}
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT test_id, status FROM debug_test_runs d WHERE id ="
                     " (SELECT MAX(id) FROM debug_test_runs WHERE test_id = d.test_id)")
            ).fetchall()
        for r in rows:
            out[r._mapping["test_id"]] = r._mapping["status"]
        return out

    def run(self, test_id: str, *, actor: str = "anonymous") -> dict:
        with self._lock:
            run_id = "testrun_" + uuid.uuid4().hex
            started = now_ts()
            with self.db.transaction() as conn:
                conn.execute(
                    text("INSERT INTO debug_test_runs (run_id, test_id, status, started_at, triggered_by)"
                         " VALUES (:rid, :tid, 'running', :now, :by)"),
                    {"rid": run_id, "tid": test_id, "now": started, "by": actor},
                )
        env, tmp = self._pytest_env()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", test_id, "-q", "--no-header",
                 "-p", "no:cacheprovider", "-o", "addopts=", f"--basetemp={os.path.join(tmp, 'pytest')}"],
                cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=300,
            )
            code = proc.returncode
            output = (proc.stdout or "")[-8000:]
            if output.strip() == "" and proc.stderr:
                output = (proc.stderr or "")[-8000:]
            status = "passed" if code == 0 else ("failed" if code != 5 else "failed")
            if code == 5:
                status = "failed"  # no tests collected = treat as failed run
        except subprocess.TimeoutExpired:
            code = None
            output = "TIMEOUT (300s)"
            status = "failed"
        finished = now_ts()
        duration_ms = (finished - started) * 1000
        with self.db.transaction() as conn:
            conn.execute(
                text("UPDATE debug_test_runs SET status=:st, duration_ms=:d, output_text=:o, finished_at=:f"
                     " WHERE run_id=:rid"),
                {"st": status, "d": duration_ms, "o": output, "f": finished, "rid": run_id},
            )
        return {"run_id": run_id, "test_id": test_id, "status": status,
                "duration_ms": duration_ms, "output": output}

    def list_tests(self) -> dict:
        items, error = self._discover()
        out: dict[str, Any] = {"items": items}
        if error:
            out["error"] = error
        return out

    def list_runs(self, *, test_id: Optional[str] = None, limit: int = 100) -> dict:
        where = []
        params: dict[str, Any] = {}
        if test_id:
            where.append("test_id = :tid")
            params["tid"] = test_id
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            rows = conn.execute(
                text(f"SELECT * FROM debug_test_runs{clause} ORDER BY id DESC LIMIT :limit"),
                {**params, "limit": limit},
            ).fetchall()
        items = [{
            "id": r._mapping["id"], "run_id": r._mapping["run_id"], "test_id": r._mapping["test_id"],
            "status": r._mapping["status"], "duration_ms": r._mapping.get("duration_ms"),
            "output": r._mapping.get("output_text"), "started_at": ts_to_iso(r._mapping.get("started_at")),
            "finished_at": ts_to_iso(r._mapping.get("finished_at")),
            "triggered_by": r._mapping.get("triggered_by"),
        } for r in rows]
        return {"items": items}

    def get_run(self, run_id: str) -> dict:
        with self.db.read() as conn:
            row = conn.execute(text("SELECT * FROM debug_test_runs WHERE run_id=:rid"),
                               {"rid": run_id}).fetchone()
        if row is None:
            return {}
        m = dict(row._mapping)
        return {"id": m["id"], "run_id": m["run_id"], "test_id": m["test_id"], "status": m["status"],
                "duration_ms": m.get("duration_ms"), "output": m.get("output_text"),
                "started_at": ts_to_iso(m.get("started_at")), "finished_at": ts_to_iso(m.get("finished_at")),
                "triggered_by": m.get("triggered_by")}
