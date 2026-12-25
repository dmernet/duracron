"""Run with python -m scripts.review22_probe in a disposable, worker-free engine."""
import asyncio
from collections import Counter
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from time import perf_counter

from sqlalchemy import event

from app.engine import Engine
from app.observability import ExecutionLogs
from app.stats import compute_stats, render_metrics
from tests.conftest import build_settings
from tests.support import simple_log_task


async def logs(engine):
    sink = ExecutionLogs(engine.log_service, SimpleNamespace(execution_id="e", run_id="r", node_id="n"))
    for _ in range(100):
        sink("info", "hello")
    await sink.close()


def run(engine):
    counts = Counter()

    @event.listens_for(engine.db.engine, "before_cursor_execute")
    def count(conn, cursor, statement, params, context, many):
        counts[statement.split()[0]] += 1

    def measure(label, fn):
        counts.clear()
        start = perf_counter()
        fn()
        print(label, dict(counts), round(1000 * (perf_counter() - start), 3), "ms")

    measure("stats", lambda: compute_stats(engine.db, engine.settings))
    measure("metrics", lambda: render_metrics(engine.db, engine.settings))
    measure("100 worker logs", lambda: asyncio.run(logs(engine)))
    engine.task_service.create_task(simple_log_task("probe"))
    engine.task_service.publish("probe", "1.0.0")
    engine.settings.max_concurrent_runs = 200
    for _ in range(100):
        engine.run_service.create_run_from_task("probe", "1.0.0")
    engine.backend.claim_job("worker", 60)
    measure("periodic recovery", lambda: engine.recovery.run_once(periodic=True))
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("""
            WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<50000)
            INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,
                subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,
                created_at,updated_at,finished_at,version,run_kind)
            SELECT 'h'||i,'history','1','hash','api','success',0,'{}',0,0,i,i,i,1,'production' FROM n
        """)
        conn.exec_driver_sql("ANALYZE")
    with engine.db.read() as conn:
        for sql in (
            "SELECT * FROM runs WHERE run_kind='production' ORDER BY created_at DESC,run_id DESC LIMIT 20 OFFSET 40000",
            "SELECT run_id FROM runs WHERE status IN ('success','failed','cancelled')"
            " AND finished_at<50000 ORDER BY finished_at,run_id LIMIT 200",
        ):
            print(conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql).all())
            measure("selection", lambda: conn.exec_driver_sql(sql).all())


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        instance = Engine(build_settings(directory))
        try:
            run(instance)
        finally:
            instance.db.dispose()
