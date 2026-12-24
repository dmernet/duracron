"""Statistics, Prometheus metrics, and Run retention (document 15)."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text

from app.core.logging import get_logger
from app.core.utils import now_ts
from app.runtime import QUEUE_PAUSED, SCHEDULER_PAUSED, get_flag
from app.storage.database import DatabaseBackend

logger = get_logger("stats")

RUN_STATUSES = ["pending", "running", "waiting", "cancelling", "success", "failed", "cancelled", "interrupted"]
TASK_VERSION_STATUSES = ["draft", "published", "deprecated"]
PLUGIN_STATUSES = ["uploaded", "enabled", "disabled", "failed", "uninstalled"]
DELIVERY_STATUSES = ["pending", "failed", "delivered", "dead"]


def _count(db: DatabaseBackend, sql: str, params: Optional[dict] = None) -> int:
    with db.read() as conn:
        return int(conn.execute(text(sql), params or {}).fetchone()._mapping["c"])


def compute_stats(db: DatabaseBackend, settings: Any, worker_pool: Any = None) -> dict:
    from app.runtime import queue_info

    now = now_ts()
    runs_total = _count(db, "SELECT COUNT(*) AS c FROM runs")
    by_status = {s: 0 for s in RUN_STATUSES}
    with db.read() as conn:
        rows = conn.execute(text("SELECT status, COUNT(*) AS c FROM runs GROUP BY status")).fetchall()
        for r in rows:
            by_status[r._mapping["status"]] = int(r._mapping["c"])
    last_24h = {
        "total": _count(db, "SELECT COUNT(*) AS c FROM runs WHERE created_at >= :n", {"n": now - 86400}),
        "success": _count(db, "SELECT COUNT(*) AS c FROM runs WHERE created_at >= :n AND status='success'",
                          {"n": now - 86400}),
        "failed": _count(db, "SELECT COUNT(*) AS c FROM runs WHERE created_at >= :n AND status='failed'",
                         {"n": now - 86400}),
        "cancelled": _count(db, "SELECT COUNT(*) AS c FROM runs WHERE created_at >= :n AND status='cancelled'",
                            {"n": now - 86400}),
        "interrupted": _count(db, "SELECT COUNT(*) AS c FROM runs WHERE created_at >= :n AND status='interrupted'",
                              {"n": now - 86400}),
    }
    versions = {s: 0 for s in TASK_VERSION_STATUSES}
    with db.read() as conn:
        rows = conn.execute(text("SELECT status, COUNT(*) AS c FROM task_versions GROUP BY status")).fetchall()
        for r in rows:
            versions[r._mapping["status"]] = int(r._mapping["c"])
    plugin_versions = {s: 0 for s in PLUGIN_STATUSES}
    with db.read() as conn:
        rows = conn.execute(text("SELECT status, COUNT(*) AS c FROM plugin_versions GROUP BY status")).fetchall()
        for r in rows:
            plugin_versions[r._mapping["status"]] = int(r._mapping["c"])
    qi = queue_info(db, settings, worker_pool)
    artifacts_total = _count(db, "SELECT COUNT(*) AS c FROM artifacts WHERE expires_at > :n", {"n": now})
    artifacts_bytes = _count(db, "SELECT COALESCE(SUM(size_bytes),0) AS c FROM artifacts WHERE expires_at > :n",
                             {"n": now})
    return {
        "runs": {"total": runs_total, "by_status": by_status, "last_24h": last_24h},
        "tasks": {"total": _count(db, "SELECT COUNT(*) AS c FROM tasks"), "versions": versions},
        "routes": {
            "total": _count(db, "SELECT COUNT(*) AS c FROM routes"),
            "enabled": _count(db, "SELECT COUNT(*) AS c FROM routes WHERE enabled=1"),
        },
        "schedules": {
            "total": _count(db, "SELECT COUNT(*) AS c FROM schedules"),
            "enabled": _count(db, "SELECT COUNT(*) AS c FROM schedules WHERE enabled=1"),
        },
        "plugins": {"versions_by_status": plugin_versions},
        "methods": {
            "available": _count(db, "SELECT COUNT(*) AS c FROM method_registry WHERE status='available'"),
            "disabled": _count(db, "SELECT COUNT(*) AS c FROM method_registry WHERE status='disabled'"),
        },
        "queue": {"pending_jobs": qi["pending_jobs"], "running_jobs": qi["running_jobs"],
                  "active_runs": qi["active_runs"]},
        "artifacts": {"total": artifacts_total, "bytes": artifacts_bytes},
    }


def render_metrics(db: DatabaseBackend, settings: Any) -> str:
    stats = compute_stats(db, settings)
    lines: list[str] = []
    lines.append("# HELP duracron_runs_total Run count by status")
    lines.append("# TYPE duracron_runs_total gauge")
    for s in RUN_STATUSES:
        lines.append(f'duracron_runs_total{{status="{s}"}} {stats["runs"]["by_status"][s]}')
    lines.append("# HELP duracron_runs_active Active production run count")
    lines.append("# TYPE duracron_runs_active gauge")
    lines.append(f"duracron_runs_active {stats['queue']['active_runs']}")
    lines.append("# HELP duracron_jobs_pending Pending job count")
    lines.append("# TYPE duracron_jobs_pending gauge")
    lines.append(f"duracron_jobs_pending {stats['queue']['pending_jobs']}")
    lines.append("# HELP duracron_jobs_running Running job count")
    lines.append("# TYPE duracron_jobs_running gauge")
    lines.append(f"duracron_jobs_running {stats['queue']['running_jobs']}")
    lines.append("# HELP duracron_queue_paused Queue paused flag")
    lines.append("# TYPE duracron_queue_paused gauge")
    lines.append(f"duracron_queue_paused {1 if get_flag(db, QUEUE_PAUSED) else 0}")
    lines.append("# HELP duracron_scheduler_paused Scheduler paused flag")
    lines.append("# TYPE duracron_scheduler_paused gauge")
    lines.append(f"duracron_scheduler_paused {1 if get_flag(db, SCHEDULER_PAUSED) else 0}")
    lines.append("# HELP duracron_tasks_total Task count")
    lines.append("# TYPE duracron_tasks_total gauge")
    lines.append(f"duracron_tasks_total {stats['tasks']['total']}")
    lines.append("# HELP duracron_plugins_total Plugin version count by status")
    lines.append("# TYPE duracron_plugins_total gauge")
    for s in PLUGIN_STATUSES:
        lines.append(f'duracron_plugins_total{{status="{s}"}} {stats["plugins"]["versions_by_status"][s]}')
    lines.append("# HELP duracron_notification_deliveries Delivery count by status")
    lines.append("# TYPE duracron_notification_deliveries gauge")
    for s in DELIVERY_STATUSES:
        c = _count(db, "SELECT COUNT(*) AS c FROM notification_deliveries WHERE status=:s", {"s": s})
        lines.append(f'duracron_notification_deliveries{{status="{s}"}} {c}')
    lines.append("# HELP duracron_artifact_bytes Total unexpired artifact bytes")
    lines.append("# TYPE duracron_artifact_bytes gauge")
    lines.append(f"duracron_artifact_bytes {stats['artifacts']['bytes']}")
    lines.append("")
    return "\n".join(lines)


def run_retention(db: DatabaseBackend, settings: Any, artifact_service: Any) -> int:
    """Delete terminal Runs older than ENGINE_RUN_RETENTION_DAYS (batched, cascading)."""
    days = int(settings.run_retention_days)
    if days <= 0:
        return 0
    cutoff = now_ts() - days * 86400
    removed = 0
    while removed < 200:
        with db.read() as conn:
            row = conn.execute(
                text("SELECT run_id FROM runs WHERE status IN ('success','failed','cancelled')"
                     " AND finished_at < :cut ORDER BY finished_at ASC LIMIT 1"),
                {"cut": cutoff},
            ).fetchone()
        if row is None:
            break
        rid = row._mapping["run_id"]
        with db.transaction() as conn:
            # cascade order: deliveries referencing events, then events, then other rows
            conn.execute(text("DELETE FROM notification_deliveries WHERE event_id IN"
                              " (SELECT id FROM execution_events WHERE run_id=:rid)"), {"rid": rid})
            # execution_jobs references node_executions, so delete jobs first
            for table in ("execution_jobs", "node_executions", "execution_checkpoints",
                          "execution_events", "node_logs", "run_signals"):
                conn.execute(text(f"DELETE FROM {table} WHERE run_id=:rid"), {"rid": rid})
            art_rows = conn.execute(text("SELECT artifact_id FROM artifacts WHERE run_id=:rid"), {"rid": rid}).fetchall()
            # Mark first so interrupted or failed file removal can be retried by sweep().
            conn.execute(text("UPDATE artifacts SET run_id=NULL, expires_at=:now WHERE run_id=:rid"),
                         {"rid": rid, "now": now_ts()})
            conn.execute(text("DELETE FROM runs WHERE run_id=:rid"), {"rid": rid})
        for ar in art_rows:
            try:
                artifact_service.purge_expired(ar.artifact_id)
            except Exception:
                logger.exception("Retention failed to unlink artifact %s", ar.artifact_id)
        removed += 1
    return removed
