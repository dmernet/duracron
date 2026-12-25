"""Local diagnostic counts and a fixed-clock scheduler check. No live Engine."""

import json
import sys
import tempfile
from collections import Counter
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[4]
    sys.path.insert(0, str(root))
    from app.core.config import Settings
    from app.observability import NodeLogService
    from app.scheduler.service import ScheduleService
    from app.stats import compute_stats, render_metrics
    from app.storage.sqlite.database import SQLiteDatabaseBackend
    from sqlalchemy import event

    results = {}
    with tempfile.TemporaryDirectory(prefix="duracron-review-") as directory:
        path = Path(directory).resolve() / "probe.db"
        url = "sqlite:///" + path.as_posix()
        config = Settings(
            data_dir=directory,
            plugin_dir=str(path.parent / "plugins"),
            database_url=url,
            node_log_max_bytes=262144,
        )
        db = SQLiteDatabaseBackend(url)
        try:
            if Path(db.path).resolve() != path:
                raise RuntimeError("Unexpected database path")
            db.create_all()
            counts = Counter()

            @event.listens_for(db.engine, "before_cursor_execute")
            def count(conn, cursor, sql, *rest):
                counts[sql.split()[0].upper()] += 1

            for fn in (compute_stats, render_metrics):
                counts.clear()
                fn(db, config)
                results[fn.__name__] = dict(counts)
            logs = NodeLogService(db, config)
            counts.clear()
            for i in range(100):
                logs.write("execution", "run", "node", "info", f"line {i}")
            results["log_write_statements"] = dict(counts)
            with db.read() as conn:
                results["immediately_visible_messages"] = conn.exec_driver_sql(
                    "SELECT count(*) FROM node_logs WHERE execution_id='execution'"
                ).scalar_one()
        finally:
            db.dispose()

    start = 1704067200
    cases = []
    for n in (1, 999, 1000, 1001, 2001):
        now = start + (n - 1) * 60
        due, cursor = ScheduleService._due_and_next(
            None, "* * * * *", "UTC", start, now
        )
        cases.append(
            {
                "due_count": n,
                "last_candidate": due[-1] if due else None,
                "expected_latest": now,
                "cursor_after_now": cursor > now,
            }
        )
    results["schedule_helper_only"] = cases
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
