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


def compute_stats(db: DatabaseBackend, settings: Any, worker_pool: Any = None) -> dict:
    from app.runtime import queue_info

    now = now_ts()
    by_status = dict.fromkeys(RUN_STATUSES, 0)
    last_24h = dict.fromkeys(("total", "success", "failed", "cancelled", "interrupted"), 0)
    with db.read() as conn:
        for status, count, recent in conn.execute(text(
            "SELECT status,count(*),sum(created_at>=:cut) FROM runs GROUP BY status"), {"cut": now - 86400}):
            by_status[status] = count
            last_24h["total"] += recent
            if status in last_24h:
                last_24h[status] = recent
        runs_total = sum(by_status.values())
        def counts(table, keys):
            values = dict.fromkeys(keys, 0)
            values.update(conn.execute(text(f"SELECT status,count(*) FROM {table} GROUP BY status")).all())
            return values

        def enabled(table):
            total, enabled_count = conn.execute(text(
                f"SELECT count(*),count(*) FILTER (WHERE enabled=1) FROM {table}")).one()
            return {"total": total, "enabled": enabled_count}

        versions = counts("task_versions", TASK_VERSION_STATUSES)
        plugins = counts("plugin_versions", PLUGIN_STATUSES)
        tasks = conn.scalar(text("SELECT count(*) FROM tasks"))
        routes = enabled("routes")
        schedules = enabled("schedules")
        methods = counts("method_registry", ("available", "disabled"))
        total, size = conn.execute(text("SELECT count(*),coalesce(sum(size_bytes),0)"
                                        " FROM artifacts WHERE expires_at>:now"), {"now": now}).one()
    qi = queue_info(db, settings, worker_pool)
    return {
        "runs": {"total": runs_total, "by_status": by_status, "last_24h": last_24h},
        "tasks": {"total": tasks, "versions": versions},
        "routes": routes, "schedules": schedules,
        "plugins": {"versions_by_status": plugins},
        "methods": {key: methods[key] for key in ("available", "disabled")},
        "queue": {key: qi[key] for key in ("pending_jobs", "running_jobs", "active_runs")},
        "artifacts": {"total": total, "bytes": size},
    }


def render_metrics(db: DatabaseBackend, settings: Any) -> str:
    with db.read() as conn:
        def grouped(table):
            return dict(conn.execute(text(f"SELECT status,count(*) FROM {table} GROUP BY status")).all())

        runs = grouped("runs")
        plugins = grouped("plugin_versions")
        jobs = grouped("execution_jobs")
        deliveries = grouped("notification_deliveries")
        active = conn.scalar(text("SELECT count(*) FROM runs WHERE coalesce(run_kind,'production')='production'"
                                  " AND status IN ('pending','running','waiting','cancelling')"))
        tasks = conn.scalar(text("SELECT count(*) FROM tasks"))
        size = conn.scalar(text("SELECT coalesce(sum(size_bytes),0) FROM artifacts WHERE expires_at>:now"),
                           {"now": now_ts()})
    lines: list[str] = []
    lines.append("# HELP duracron_runs_total Run count by status")
    lines.append("# TYPE duracron_runs_total gauge")
    for s in RUN_STATUSES:
        lines.append(f'duracron_runs_total{{status="{s}"}} {runs.get(s, 0)}')
    lines.append("# HELP duracron_runs_active Active production run count")
    lines.append("# TYPE duracron_runs_active gauge")
    lines.append(f"duracron_runs_active {active}")
    lines.append("# HELP duracron_jobs_pending Pending job count")
    lines.append("# TYPE duracron_jobs_pending gauge")
    lines.append(f"duracron_jobs_pending {jobs.get('pending', 0)}")
    lines.append("# HELP duracron_jobs_running Running job count")
    lines.append("# TYPE duracron_jobs_running gauge")
    lines.append(f"duracron_jobs_running {jobs.get('running', 0)}")
    lines.append("# HELP duracron_queue_paused Queue paused flag")
    lines.append("# TYPE duracron_queue_paused gauge")
    lines.append(f"duracron_queue_paused {1 if get_flag(db, QUEUE_PAUSED) else 0}")
    lines.append("# HELP duracron_scheduler_paused Scheduler paused flag")
    lines.append("# TYPE duracron_scheduler_paused gauge")
    lines.append(f"duracron_scheduler_paused {1 if get_flag(db, SCHEDULER_PAUSED) else 0}")
    lines.append("# HELP duracron_tasks_total Task count")
    lines.append("# TYPE duracron_tasks_total gauge")
    lines.append(f"duracron_tasks_total {tasks}")
    lines.append("# HELP duracron_plugins_total Plugin version count by status")
    lines.append("# TYPE duracron_plugins_total gauge")
    for s in PLUGIN_STATUSES:
        lines.append(f'duracron_plugins_total{{status="{s}"}} {plugins.get(s, 0)}')
    lines.append("# HELP duracron_notification_deliveries Delivery count by status")
    lines.append("# TYPE duracron_notification_deliveries gauge")
    for s in DELIVERY_STATUSES:
        c = deliveries.get(s, 0)
        lines.append(f'duracron_notification_deliveries{{status="{s}"}} {c}')
    lines.append("# HELP duracron_artifact_bytes Total unexpired artifact bytes")
    lines.append("# TYPE duracron_artifact_bytes gauge")
    lines.append(f"duracron_artifact_bytes {size}")
    lines.append("")
    return "\n".join(lines)


def run_retention(db: DatabaseBackend, settings: Any, artifact_service: Any) -> int:
    """Delete terminal Runs older than ENGINE_RUN_RETENTION_DAYS (batched, cascading)."""
    days = int(settings.run_retention_days)
    if days <= 0:
        return 0
    cutoff = now_ts() - days * 86400
    removed = 0
    with db.read() as conn:
        candidates = conn.scalars(text(
            "SELECT run_id FROM runs WHERE status IN ('success','failed','cancelled')"
            " AND finished_at < :cut ORDER BY finished_at,run_id LIMIT 200"), {"cut": cutoff}).all()
    for rid in candidates:
        with db.transaction() as conn:
            if not conn.scalar(text(
                "SELECT 1 FROM runs WHERE run_id=:rid AND status IN ('success','failed','cancelled')"
                " AND finished_at < :cut"), {"rid": rid, "cut": cutoff}):
                continue
            # cascade order: deliveries referencing events, then events, then other rows
            conn.execute(text("DELETE FROM notification_deliveries WHERE event_id IN"
                              " (SELECT id FROM execution_events WHERE run_id=:rid)"), {"rid": rid})
            stream_ids = conn.execute(text("SELECT stream_id FROM stream_sessions WHERE run_id=:rid"),
                                      {"rid": rid}).scalars().all()
            if stream_ids:
                conn.execute(text("DELETE FROM stream_events WHERE stream_id IN"
                                  " (SELECT stream_id FROM stream_sessions WHERE run_id=:rid)"), {"rid": rid})
                conn.execute(text("DELETE FROM stream_sessions WHERE run_id=:rid"), {"rid": rid})
            # execution_jobs references node_executions, so delete jobs first
            for table in ("execution_jobs", "node_executions", "execution_checkpoints",
                          "execution_events", "node_logs", "log_usage", "run_signals",
                          "debug_test_runs", "run_definitions"):
                conn.execute(text(f"DELETE FROM {table} WHERE run_id=:rid"), {"rid": rid})
            art_rows = conn.execute(text("SELECT artifact_id FROM artifacts WHERE run_id=:rid"), {"rid": rid}).fetchall()
            # Mark first so interrupted or failed file removal can be retried by sweep().
            conn.execute(text("UPDATE artifacts SET run_id=NULL, expires_at=:now WHERE run_id=:rid"),
                         {"rid": rid, "now": now_ts()})
            from app.core.workdirs import after_commit
            after_commit(conn,rid)
            conn.execute(text("DELETE FROM runs WHERE run_id=:rid"), {"rid": rid})
        for ar in art_rows:
            try:
                artifact_service.purge_expired(ar.artifact_id)
            except Exception:
                logger.exception("Retention failed to unlink artifact %s", ar.artifact_id)
        removed += 1
    return removed
