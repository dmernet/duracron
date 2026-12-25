"""Stage 3 performance evidence for review 22 (R11-R16, P2, P6-P9).

Run from the repository root::

    .venv/bin/python -m scripts.review22_benchmark > evidence.json

Every section uses disposable file-backed storage under a fresh temporary
directory. The script does not touch the project data directory.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import resource
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from collections import Counter
from contextlib import contextmanager
from types import SimpleNamespace

from sqlalchemy import text

from tests.conftest import build_settings


def rss_bytes() -> int:
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def pct(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    def at(q: float) -> float:
        import math
        index = math.ceil(q * len(ordered)) - 1
        return ordered[index]
    return {
        "count": len(ordered),
        "p50": round(at(0.50), 4),
        "p95": round(at(0.95), 4),
        "p99": round(at(0.99), 4),
        "max": round(ordered[-1], 4),
        "mean": round(statistics.fmean(ordered), 4),
    }


def timed(fn, repeat: int = 5) -> dict:
    samples = []
    result = None
    for _ in range(repeat):
        started = time.perf_counter()
        result = fn()
        samples.append((time.perf_counter() - started) * 1000)
    return {"median_ms": round(statistics.median(samples), 4),
            "min_ms": round(min(samples), 4), "runs": repeat}, result


def wal_bytes(path: str) -> int:
    target = path + "-wal"
    return os.path.getsize(target) if os.path.exists(target) else 0


def file_size(path: str) -> int:
    return os.path.getsize(path) if os.path.exists(path) else 0


@contextmanager
def temp_engine(**overrides):
    from app.engine import Engine
    with tempfile.TemporaryDirectory() as directory:
        settings = build_settings(directory, **overrides)
        engine = Engine(settings)
        try:
            yield engine
        finally:
            try:
                engine.db.dispose()
            except Exception:
                pass


def count_statements(engine):
    from sqlalchemy import event
    counts: Counter = Counter()
    statements: list[str] = []

    def spy(conn, cursor, statement, params, context, many):
        head = statement.split()[0].upper() if statement.strip() else ""
        counts[head] += 1
        statements.append(statement)

    event.listen(engine.db.engine, "before_cursor_execute", spy)
    return counts, statements, lambda: event.remove(engine.db.engine, "before_cursor_execute", spy)


# ---------------------------------------------------------------------------
# R11: read lock scope and timing split
# ---------------------------------------------------------------------------
def r11_lock_split() -> dict:
    from app.runtime import QUEUE_PAUSED, get_flag
    from app.core.utils import now_ts

    def run_case(mode: str) -> dict:
        with temp_engine(snapshot=0) as engine:
            held, release = threading.Event(), threading.Event()

            def reader_old():
                with engine.db._lock:
                    conn = engine.db._connect_autocommit()
                    try:
                        conn.exec_driver_sql("BEGIN")
                        conn.exec_driver_sql("SELECT 1").fetchall()
                        held.set()
                        time.sleep(0.15)
                    finally:
                        try:
                            conn.exec_driver_sql("ROLLBACK")
                        finally:
                            conn.close()

            def reader_new():
                with engine.db.read() as conn:
                    conn.exec_driver_sql("SELECT 1").fetchall()
                    held.set()
                    release.wait(timeout=5)

            with engine.db.transaction() as conn:
                conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS probe(x INTEGER)")

            thread = threading.Thread(target=reader_old if mode == "baseline_lock" else reader_new)
            thread.start()
            assert held.wait(timeout=5)
            write_elapsed = None
            if mode != "baseline_lock":
                # A writer is not blocked by the reader's WAL snapshot.
                write_started = time.monotonic()
                with engine.db.transaction() as conn:
                    conn.exec_driver_sql("INSERT INTO probe(x) VALUES(1)")
                write_elapsed = round((time.monotonic() - write_started) * 1000, 4)
            start = time.monotonic()
            get_flag(engine.db, QUEUE_PAUSED)
            flag_elapsed = (time.monotonic() - start) * 1000
            start = time.monotonic()
            claimed = engine.backend.claim_job("empty", 10)
            claim_elapsed = (time.monotonic() - start) * 1000
            assert claimed is None
            release.set()
            thread.join(timeout=5)
            return {
                "injected_hold": True,
                "get_flag_ms": round(flag_elapsed, 4),
                "empty_claim_ms": round(claim_elapsed, 4),
                "concurrent_writer_ms": write_elapsed,
            }

    baseline = run_case("baseline_lock")
    candidate = run_case("candidate_read")

    with temp_engine() as engine:
        # Writer holds the transaction for 150 ms; a read must not wait on the lock.
        entered = threading.Event()
        with engine.db.transaction() as conn:
            conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS probe(x INTEGER)")

        def writer():
            with engine.db.transaction() as conn:
                conn.exec_driver_sql("INSERT INTO probe(x) VALUES(2)")
                entered.set()
                time.sleep(0.15)

        thread = threading.Thread(target=writer)
        thread.start()
        assert entered.wait(timeout=5)
        engine.db.timings.reset()
        start = time.monotonic()
        with engine.db.read() as conn:
            conn.exec_driver_sql("SELECT 1").scalar()
        read_under_writer_ms = (time.monotonic() - start) * 1000
        start = time.monotonic()
        with engine.db.transaction() as conn:
            conn.exec_driver_sql("INSERT INTO probe(x) VALUES(3)")
        write_wait_ms = (time.monotonic() - start) * 1000
        thread.join(timeout=5)
        timings = engine.db.timing_stats()

    return {
        "baseline_serialized_read": baseline,
        "candidate_unlocked_read": candidate,
        "candidate_read_under_writer_ms": round(read_under_writer_ms, 4),
        "candidate_write_wait_behind_writer_ms": round(write_wait_ms, 4),
        "timing_keys": {name: sorted(stats) for name, stats in timings.items()},
        "timing_sample": {name: {k: round(v, 4) if isinstance(v, float) else v
                                 for k, v in stats.items()} for name, stats in timings.items()},
    }


# ---------------------------------------------------------------------------
# R12 / R13: query plans, page latency, insert overhead and database size
# ---------------------------------------------------------------------------
ROWS = 50000
PAGE_SQL = ("SELECT * FROM runs WHERE run_kind='production'"
            " ORDER BY created_at DESC, run_id DESC LIMIT 20 OFFSET :offset")
COUNT_SQL = "SELECT COUNT(*) FROM runs WHERE run_kind='production'"
OLDEST_SQL = ("SELECT run_id FROM runs WHERE status IN ('success','failed','cancelled')"
              " AND finished_at<:cut ORDER BY finished_at ASC, run_id ASC LIMIT 200")
CANDIDATE_DDL = (
    "CREATE INDEX IF NOT EXISTS ix_runs_kind_page ON runs(run_kind, created_at, run_id)",
    "CREATE INDEX IF NOT EXISTS ix_runs_page ON runs(created_at, run_id)",
    "CREATE INDEX IF NOT EXISTS ix_runs_retention ON runs(finished_at, run_id)"
    " WHERE status IN ('success','failed','cancelled')",
)


def r12_r13_plans() -> dict:
    from app.storage.sqlite.database import SQLiteDatabaseBackend

    with tempfile.TemporaryDirectory() as directory:
        url = "sqlite:///" + os.path.join(directory, "plans.db").replace("\\", "/")
        db = SQLiteDatabaseBackend(url)
        try:
            db.create_all()
            with db.transaction() as conn:
                conn.exec_driver_sql("""
                    WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<:total)
                    INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,
                        subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,
                        created_at,updated_at,finished_at,version,run_kind)
                    SELECT 'h'||i,'history','1','hash','api','success',0,'{}',0,0,i,i,i,1,'production' FROM n
                """, {"total": ROWS})
                for name in ("ix_runs_kind_page", "ix_runs_page", "ix_runs_retention"):
                    conn.exec_driver_sql(f"DROP INDEX IF EXISTS {name}")

            def measure(label: str) -> dict:
                result = {}
                with db.read() as conn:
                    for name, sql, params in (
                        ("page_first_20", PAGE_SQL, {"offset": 0}),
                        ("page_offset_40000", PAGE_SQL, {"offset": 40000}),
                        ("production_count", COUNT_SQL, {}),
                        ("oldest_200", OLDEST_SQL, {"cut": 45000}),
                    ):
                        plan = [row[3] for row in conn.execute(
                            text("EXPLAIN QUERY PLAN " + sql), params).all()]
                        timing, fetched = timed(lambda s=sql, p=params: conn.execute(text(s), p).all())
                        result[name] = {
                            "plan": plan,
                            "rows": len(fetched),
                            **timing,
                        }
                result["label"] = label
                return result

            baseline = measure("baseline_existing_indexes")
            with db.transaction() as conn:
                for sql in CANDIDATE_DDL:
                    conn.exec_driver_sql(sql)
            without_analyze = measure("candidate_before_analyze")
            with db.transaction() as conn:
                conn.exec_driver_sql("ANALYZE")
            candidate = measure("candidate_after_analyze")
            with db.read() as conn:
                page_ids = []
                for offset in (0, 20, 39980):
                    page_ids.append([
                        row[0] for row in conn.exec_driver_sql(PAGE_SQL, {"offset": offset}).all()
                    ])
                total = conn.exec_driver_sql(COUNT_SQL).scalar()
                db_size = {"main_bytes": file_size(db.path), "wal_bytes": wal_bytes(db.path)}
                indexes = [row[0] for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='runs'"
                    " ORDER BY name").all()]
        finally:
            db.dispose()

        # Equal timestamps across a page boundary stay deterministic with a unique tie-breaker.
        tie_url = "sqlite:///" + os.path.join(directory, "tie.db").replace("\\", "/")
        tie_db = SQLiteDatabaseBackend(tie_url)
        try:
            tie_db.create_all()
            with tie_db.transaction() as conn:
                for i in range(45):
                    conn.execute(text(
                        "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                        "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                        "created_at,updated_at,version,run_kind)"
                        " VALUES(:rid,'tie','1','hash','api','success',0,'{}',0,0,1000,1000,1,'production')"),
                        {"rid": f"tie-{i:03d}"})
            with tie_db.read() as conn:
                page_rows = [row[0] for row in conn.execute(
                    text("SELECT run_id FROM runs WHERE run_kind='production'"
                         " ORDER BY created_at DESC, run_id DESC LIMIT 20")).all()]
                next_rows = [row[0] for row in conn.execute(
                    text("SELECT run_id FROM runs WHERE run_kind='production'"
                         " ORDER BY created_at DESC, run_id DESC LIMIT 20 OFFSET 20")).all()]
                full = [row[0] for row in conn.execute(
                    text("SELECT run_id FROM runs WHERE run_kind='production'"
                         " ORDER BY created_at DESC, run_id DESC")).all()]
            tie_check = {
                "page_one": len(page_rows),
                "page_two": len(next_rows),
                "unique": len(set(page_rows + next_rows)) == 40,
                "matches_full_ordered": page_rows + next_rows == full[:40],
            }
        finally:
            tie_db.dispose()

        # Insert overhead and database size with and without the candidate indexes.
        insert_cost = {}
        for label, with_indexes in (("baseline", False), ("candidate", True)):
            path = os.path.join(directory, f"insert-{label}.db").replace("\\", "/")
            backend = SQLiteDatabaseBackend("sqlite:///" + path)
            try:
                backend.create_all()
                if not with_indexes:
                    with backend.transaction() as conn:
                        for name in ("ix_runs_kind_page", "ix_runs_page", "ix_runs_retention"):
                            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {name}")
                payload = [
                    dict(rid=f"i{i}", task="t", version="1", digest="h", source="api", status="success",
                         depth=0, snapshot="{}", committed=0, cancel=0, created=float(i), updated=float(i),
                         finished=float(i) if i % 2 else None, version_no=1, kind="production")
                    for i in range(20000)
                ]
                started = time.perf_counter()
                with backend.transaction() as conn:
                    conn.execute(text(
                        "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                        "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                        "created_at,updated_at,finished_at,version,run_kind)"
                        " VALUES(:rid,:task,:version,:digest,:source,:status,:depth,:snapshot,:committed,"
                        ":cancel,:created,:updated,:finished,:version_no,:kind)"), payload)
                elapsed = (time.perf_counter() - started) * 1000
                insert_cost[label] = {
                    "rows": len(payload), "insert_ms": round(elapsed, 3),
                    "main_bytes": file_size(path), "wal_bytes": wal_bytes(path),
                }
            finally:
                backend.dispose()

    return {
        "workload": {"runs": ROWS, "run_kind": "production", "status": "success",
                     "created_at": "1..50000", "finished_at": "1..50000"},
        "baseline": baseline,
        "candidate_before_analyze": without_analyze,
        "candidate_after_analyze": candidate,
        "snapshot_pages": {"first_20": page_ids[0][:5], "offset_20_first": page_ids[1][:5],
                           "total": total, "sizes": [len(p) for p in page_ids]},
        "indexes": indexes,
        "database_size": db_size,
        "equal_timestamp_page_check": tie_check,
        "insert_cost": insert_cost,
    }


# ---------------------------------------------------------------------------
# R14: periodic recovery statement counts for healthy rows
# ---------------------------------------------------------------------------
def r14_recovery() -> dict:
    from tests.support import simple_log_task

    with temp_engine(max_concurrent_runs=200) as engine:
        engine.task_service.create_task(simple_log_task("probe"))
        engine.task_service.publish("probe", "1.0.0")
        for _ in range(100):
            engine.run_service.create_run_from_task("probe", "1.0.0", {})
        engine.backend.claim_job("holder", 300)
        counts, statements, stop = count_statements(engine)
        try:
            started = time.perf_counter()
            engine.recovery.run_once(periodic=True)
            elapsed_ms = (time.perf_counter() - started) * 1000
            periodic = dict(engine.backend.recovery_counts)
        finally:
            stop()
        return {
            "workload": {"active_runs": 100, "claimed": 1, "pending": 99, "lease_seconds": 300},
            "periodic": {
                "elapsed_ms": round(elapsed_ms, 3),
                "sql_head_counts": dict(counts),
                "write_statements": sum(counts[k] for k in ("INSERT", "UPDATE", "DELETE", "REPLACE")),
                "begin_immediate": sum(1 for s in statements if s.startswith("BEGIN IMMEDIATE")),
                "commit": sum(1 for s in statements if s.strip() == "COMMIT"),
                "recovery_counts": periodic,
            },
            "review_baseline": {"selects": 803, "begin_immediate": 100, "commits": 100,
                                "updates_or_inserts": 0, "elapsed_ms": 45.9},
        }


# ---------------------------------------------------------------------------
# R16: business query fetch bounds and memory
# ---------------------------------------------------------------------------
def r16_business_budget() -> dict:
    from app.core.errors import EngineError
    from app.methods.base import MethodBusinessError
    from app.storage.business import SqliteBusinessAdapter

    with tempfile.TemporaryDirectory() as directory:
        adapter = SqliteBusinessAdapter(os.path.join(directory, "business.db"))
        adapter.execute("CREATE TABLE sample(x TEXT)")
        rows = [("x" * 128,) for _ in range(50000)]
        conn = sqlite3.connect(adapter.path)
        try:
            conn.executemany("INSERT INTO sample(x) VALUES (?)", rows)
            conn.commit()
        finally:
            conn.close()

        tracemalloc.start()
        tracemalloc.reset_peak()
        started = time.perf_counter()
        result = adapter.query("select x from sample")
        unbounded_ms = (time.perf_counter() - started) * 1000
        _, unbounded_peak = tracemalloc.get_traced_memory()
        keep = result
        tracemalloc.stop()
        del keep

        bounded_results = {}
        for label, budget in (("default_1_mib", 1024 * 1024), ("tiny_1024", 1024)):
            tracemalloc.start()
            tracemalloc.reset_peak()
            started = time.perf_counter()
            try:
                adapter.query_bounded("select x from sample", None, budget)
                outcome = {"rows": 50000, "error": None}
            except MethodBusinessError as exc:
                outcome = {"rows": None, "error": exc.code,
                           "details": getattr(exc, "details", None)}
            elapsed = (time.perf_counter() - started) * 1000
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            bounded_results[label] = {
                "elapsed_ms": round(elapsed, 3), "peak_bytes": peak, **outcome,
            }

        started = time.perf_counter()
        small = adapter.query("SELECT 1 AS one")
        small_ms = (time.perf_counter() - started) * 1000
        small_ok = small["row_count"] == 1

        # Exact limit and one byte over, including JSON wrapper/escaping overhead.
        sql = "SELECT 'cafe' AS value UNION ALL SELECT 'quote\"'"
        expected = adapter.query(sql)
        from app.core.utils import compact_json_bytes
        exact = compact_json_bytes(expected)
        exact_result = adapter.query_bounded(sql, None, exact)
        over_error = None
        try:
            adapter.query_bounded(sql, None, exact - 1)
        except MethodBusinessError as exc:
            over_error = exc.code

        # A single oversized value is detected without returning it.
        adapter.execute("CREATE TABLE big(v TEXT)")
        adapter.execute("INSERT INTO big(v) VALUES (?)", ["x" * 200000])
        tracemalloc.start()
        tracemalloc.reset_peak()
        big_error = None
        try:
            adapter.query_bounded("SELECT v FROM big", None, 1024)
        except MethodBusinessError as exc:
            big_error = exc.code
        _, big_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        return {
            "workload": {"rows": 50000, "row_ascii_chars": 128, "budget_default": 1024 * 1024},
            "unbounded": {"elapsed_ms": round(unbounded_ms, 3), "peak_bytes": unbounded_peak,
                          "row_count": result["row_count"]},
            "review_baseline_peak_bytes": 23330384,
            "bounded": bounded_results,
            "small_query_after_limit": {"elapsed_ms": round(small_ms, 3), "ok": small_ok},
            "exact_limit": {"bytes": exact, "matches_unbounded": exact_result == expected,
                            "one_byte_over_error": over_error},
            "single_large_value": {"value_chars": 200000, "error": big_error, "peak_bytes": big_peak},
        }


# ---------------------------------------------------------------------------
# P2: statistics SELECT counts
# ---------------------------------------------------------------------------
def p2_stats() -> dict:
    from app.stats import compute_stats, render_metrics
    from app.core.utils import now_ts

    def measure(engine, label: str, fixture: dict) -> dict:
        counts, statements, stop = count_statements(engine)
        try:
            stats_started = time.perf_counter()
            stats = compute_stats(engine.db, engine.settings)
            stats_ms = (time.perf_counter() - stats_started) * 1000
            stats_selects = counts["SELECT"]
            counts.clear()
            metric_started = time.perf_counter()
            metrics = render_metrics(engine.db, engine.settings)
            metrics_ms = (time.perf_counter() - metric_started) * 1000
            metrics_selects = counts["SELECT"]
        finally:
            stop()
        return {
            "label": label,
            "fixture": fixture,
            "compute_stats_selects": stats_selects,
            "render_metrics_selects": metrics_selects,
            "compute_stats_ms": round(stats_ms, 3),
            "render_metrics_ms": round(metrics_ms, 3),
            "stats_keys": sorted(stats),
            "metric_lines": len([line for line in metrics.splitlines() if line and not line.startswith("#")]),
        }

    results = []
    with temp_engine() as engine:
        results.append(measure(engine, "empty", {"runs": 0}))
    with temp_engine() as engine:
        from tests.support import simple_log_task
        engine.task_service.create_task(simple_log_task("t"))
        engine.task_service.publish("t", "1.0.0")
        now = now_ts()
        with engine.db.transaction() as conn:
            for i in range(120):
                status = ("success", "failed", "cancelled", "interrupted", "running")[i % 5]
                created = now - 1000 if i % 3 else now - 86400 * 3
                conn.execute(text(
                    "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                    "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                    "created_at,updated_at,version,run_kind)"
                    " VALUES(:rid,'t','1','h','api',:status,0,'{}',0,0,:created,:updated,1,:kind)"),
                    {"rid": f"r{i}", "status": status, "created": created, "updated": created,
                     "kind": "production" if i < 100 else "test"})
            conn.execute(text(
                "INSERT INTO artifacts(artifact_id,name,content_type,size_bytes,sha256,storage_relpath,"
                "run_id,expires_at,created_at)"
                " VALUES('a1','n','text/plain',10,'x','a1','r0',:exp,:now)"),
                {"exp": now + 100, "now": now})
        results.append(measure(engine, "mixed", {"runs": 120, "production": 100, "test": 20,
                                                 "kinds": 5, "states": 5}))
    return {
        "review_baseline": {"compute_stats_selects": 26, "render_metrics_including_stats_selects": 32},
        "cases": results,
    }


# ---------------------------------------------------------------------------
# P6: Function replay passes and cache lookups
# ---------------------------------------------------------------------------
def p6_replay() -> dict:
    import app.functions.registry as registry
    from app.functions.language import Evaluation
    from app.functions.registry import NeedValue, outside_transaction, resolve

    class Backend:
        def __init__(self):
            self.calls = 0
        def evaluate_function(self, call):
            self.calls += 1
            return call.args[0] if call.args else "ok"

    binding = dict(function_id="test.fn", version="1.0.0", provider_id="test",
                   provider_version="1.0.0", provider_type="plugin")

    def make_root():
        evaluation = Evaluation(
            {"expression_language": "dc1", "expression_timezone": "UTC",
             "_bindings": {"test.fn": binding}}, 1704067200.0, lambda: False)
        evaluation.budget = 10**6
        return {"input": {}, "_dc1": evaluation}

    lookups = [0]
    original_resolve = registry.resolve

    def counting_resolve(*args, **kwargs):
        lookups[0] += 1
        return original_resolve(*args, **kwargs)

    class SequentialHost:
        def __init__(self, backend):
            self.registry = SimpleNamespace(_plugin_provider=SimpleNamespace(backend=backend))
            self.passes = 0
        @outside_transaction
        def run(self, root, count):
            self.passes += 1
            return [registry.resolve(binding, [i]) for i in range(count)]

    class CollectionHost:
        def __init__(self, backend):
            self.registry = SimpleNamespace(_plugin_provider=SimpleNamespace(backend=backend))
            self.passes = 0
        @outside_transaction
        def run(self, root, count):
            from app.task_engine.expressions import resolve_value
            self.passes += 1
            return resolve_value({f"k{i}": f"${{test.fn({i})}}" for i in range(count)}, root)

    results = {"sequential_chain": {}, "independent_collection": {}}
    registry.resolve = counting_resolve
    try:
        for label, host_cls in (("sequential_chain", SequentialHost),
                                ("independent_collection", CollectionHost)):
            for n in (1, 10, 50, 100):
                backend = Backend()
                host = host_cls(backend)
                lookups[0] = 0
                value = host.run(make_root(), n)
                if label == "independent_collection":
                    assert value == {f"k{i}": i for i in range(n)}
                else:
                    assert value == list(range(n))
                results[label][str(n)] = {
                    "passes": host.passes,
                    "provider_calls": backend.calls,
                    "lookups": lookups[0],
                }
    finally:
        registry.resolve = original_resolve
    return {
        "review_baseline_sequential": {"1": 2, "10": 65, "50": 1325, "100": 5150},
        "results": results,
    }


# ---------------------------------------------------------------------------
# P7: exact-version snapshot and catalog lifecycle
# ---------------------------------------------------------------------------
def function_plugin(plugin_id: str, function_id: str, version: str = "1.0.0") -> bytes:
    manifest = dict(
        manifest_version=2, name=plugin_id, plugin_id=plugin_id, version=version,
        engine_api_version="^1.0",
        functions=[dict(function_id=function_id, version=version, entrypoint="functions:run",
                        parameters=[], errors=[], examples=[dict(args=[], result="ok")], return_schema={"type": "string"})],
    )
    files = {
        "manifest.json": json.dumps(manifest),
        "__init__.py": "",
        "functions.py": "def run():\n    return 'ok'\n",
    }
    import io
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(f"{plugin_id}/{name}", content)
    return buffer.getvalue()


def p7_catalog() -> dict:
    from app.functions.registry import catalog, snapshot
    from tests.support import log_node, edge, start_node, end_node, method_node

    with temp_engine() as engine:
        for i in range(12):
            plugin_id = f"p{i:02d}"
            engine.plugin_manager.upload_plugin(function_plugin(plugin_id, f"{plugin_id}.echo"))
            engine.plugin_manager.enable_plugin(plugin_id, "1.0.0")
        engine.task_service.create_task({
            "task_id": "pin_only", "name": "pin_only", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "settings": {"expression_language": "dc1"},
            "nodes": [start_node(), method_node("use", "core.log",
                                                inputs={"message": "${p00.echo()}"}), end_node()],
            "edges": [edge("start", "use"), edge("use", "end")],
        })
        engine.task_service.publish("pin_only", "1.0.0")

        parses = [0]
        original_loads = catalog.__globals__["json"].loads

        def counting_loads(*args, **kwargs):
            parses[0] += 1
            return original_loads(*args, **kwargs)

        catalog.__globals__["json"].loads = counting_loads
        try:
            counts, statements, stop = count_statements(engine)
            try:
                with engine.db.read() as conn:
                    started = time.perf_counter()
                    rows = list(catalog(conn))
                    catalog_ms = (time.perf_counter() - started) * 1000
                catalog_selects = counts["SELECT"]
                catalog_parses = parses[0]
                counts.clear()
                parses[0] = 0
                with engine.db.read() as conn:
                    started = time.perf_counter()
                    pins = snapshot(conn, "pin_only", "1.0.0")
                    snapshot_ms = (time.perf_counter() - started) * 1000
                snapshot_selects = counts["SELECT"]
                snapshot_parses = parses[0]
            finally:
                stop()
        finally:
            catalog.__globals__["json"].loads = original_loads

        # Lifecycle: disable one version and verify page/total change deterministically.
        first_page = rows[:20]
        engine.plugin_manager.disable_plugin("p11", "1.0.0")
        with engine.db.read() as conn:
            after = list(catalog(conn))
        engine.plugin_manager.delete_plugin_version("p10", "1.0.0")
        with engine.db.read() as conn:
            final = list(catalog(conn))

    return {
        "workload": {"plugin_versions_enabled": 12, "functions_per_plugin": 1,
                     "core_builtin_functions": len(rows) - 12},
        "catalog": {"total": len(rows), "selects": catalog_selects,
                    "manifest_parses": catalog_parses,
                    "elapsed_ms": round(catalog_ms, 3),
                    "first_page_rows": len(first_page)},
        "snapshot_single_pin": {"pins": pins, "selects": snapshot_selects,
                                "manifest_parses": snapshot_parses,
                                "elapsed_ms": round(snapshot_ms, 3)},
        "lifecycle": {"after_disable_total": len(after),
                      "disabled_present": any(r["function_id"] == "p11.echo" and r["status"] == "disabled"
                                              for r in after),
                      "after_delete_total": len(final),
                      "deleted_absent": all(r["provider_id"] != "p10" for r in final)},
        "pagination_preserved": len(first_page) == min(20, len(rows)),
    }


# ---------------------------------------------------------------------------
# P8: business plan simulation bounds
# ---------------------------------------------------------------------------
def p8_plan_simulation() -> dict:
    import app.bundle_plans  # noqa: F401  (ensures adapter wiring)
    from app.storage.business import SqliteBusinessAdapter
    from app.storage.business_plan import digest

    with tempfile.TemporaryDirectory() as directory:
        adapter = SqliteBusinessAdapter(os.path.join(directory, "business.db"))
        created = []
        original_mkstemp = tempfile.mkstemp

        def spy(*args, **kwargs):
            fd, path = original_mkstemp(*args, **kwargs)
            created.append(path)
            return fd, path

        tempfile.mkstemp = spy
        original_copy = adapter._copy_for_simulation
        copied_bytes = []

        def copy_spy(*args, **kwargs):
            copy, path = original_copy(*args, **kwargs)
            copied_bytes.append(file_size(path))
            return copy, path

        adapter._copy_for_simulation = copy_spy
        try:
            schema_doc = {
                "key": "orders", "table": "orders", "revision": 1,
                "columns": [dict(name="id", type="integer", primary=True),
                            dict(name="label", type="text")],
            }
            base_docs = {"schemas": [schema_doc], "seeds": [], "samples": [], "migrations": []}
            include_schema = {"schemas": True, "seeds": False, "samples": False, "migrations": False}
            include_seed = {"schemas": False, "seeds": True, "samples": False, "migrations": False}

            def plan(label: str, docs: dict, include: dict, owners: dict, budget: int) -> dict:
                created.clear()
                copied_bytes.clear()
                adapter.plan_temp_bytes = budget
                tracemalloc.start()
                tracemalloc.reset_peak()
                started = time.perf_counter()
                error = None
                result = None
                try:
                    with adapter.transaction(write=True) as db:
                        plan_result = adapter.plan_changes(db, docs, include, owners, {}, "testkit")
                    result = plan_result
                except Exception as exc:  # noqa: BLE001
                    error = getattr(exc, "code", type(exc).__name__)
                elapsed = (time.perf_counter() - started) * 1000
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                leftovers = [path for path in created if os.path.exists(path)]
                return {
                    "case": label,
                    "error": error,
                    "elapsed_ms": round(elapsed, 3),
                    "peak_bytes": peak,
                    "temp_files": len(created),
                    "temp_bytes": sum(copied_bytes),
                    "temp_leftovers": len(leftovers),
                    "decision": None if result is None else {
                        "items": [(i["kind"], i["key"], i["action"]) for i in result["items"]],
                        "steps": len(result["steps"]),
                        "digest": digest(result)[:16],
                    },
                }

            cases = []
            cases.append(plan("schema_only_new_table", base_docs, include_schema, {}, 64 * 1024 * 1024))
            with adapter.transaction(write=True) as db:
                applied = adapter.apply_changes(
                    db, "op-schema", "plan-schema", base_docs, include_schema, {}, {}, "testkit")
            owners = {
                key: {"table_name": value[0], "revision": value[1], "physical_hash": value[2]}
                for key, value in applied["owners"].items()
            }
            with adapter.transaction(write=True) as db:
                db.execute("INSERT INTO orders(id,label) VALUES (1,'a')")

            empty_seed = {"key": "empty", "schema": "orders", "match": ["id"], "rows": []}
            empty_docs = {**base_docs, "seeds": [empty_seed]}
            cases.append(plan("new_empty_table_seed", empty_docs, include_seed, owners, 64 * 1024 * 1024))

            dup_seed = {"key": "dup", "schema": "orders", "match": ["id"],
                        "rows": [dict(id=1, label="a"), dict(id=2, label="b"), dict(id=1, label="c")]}
            dup_docs = {**base_docs, "seeds": [dup_seed]}
            cases.append(plan("duplicate_key_in_final_batch", dup_docs, include_seed, owners,
                              64 * 1024 * 1024))
            full_seed = {"key": "full", "schema": "orders", "match": ["id"],
                         "rows": [dict(id=100, label="new")]}
            full_docs = {**base_docs, "seeds": [full_seed]}
            cases.append(plan("within_budget_conflict", full_docs, include_seed, owners,
                              64 * 1024 * 1024))
            cases.append(plan("budget_exceeded", full_docs, include_seed, owners, 0))
        finally:
            tempfile.mkstemp = original_mkstemp
            adapter._copy_for_simulation = original_copy
    return {
        "workload": {"business_rows": 1, "columns": 2, "seed_rows_max": 3,
                     "default_temp_budget_bytes": 64 * 1024 * 1024},
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# Stage 3: mixed file-backed workload, baseline vs candidate query plans
# ---------------------------------------------------------------------------
def seed_history(engine,history_runs,now):
    # Seed recent history (not eligible for retention) and expired terminal runs.
    with engine.db.transaction() as conn:
        if history_runs:
            conn.exec_driver_sql("""
                WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<:total)
                INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,
                    subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,
                    created_at,updated_at,finished_at,version,run_kind)
                SELECT 'hist'||i,'history','1','hash','api','success',0,'{}',0,0,
                    :now-i*0.001,:now-i*0.001,:now-i*0.001,1,'production' FROM n
            """, {"total": history_runs, "now": now})
        expired_ids = []
        for i in range(60):
            rid = f"expired{i:03d}"
            expired_ids.append(rid)
            conn.execute(text(
                "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                "created_at,updated_at,finished_at,version,run_kind)"
                " VALUES(:rid,'history','1','hash','api','success',0,'{}',0,0,:old,:old,:old,1,'production')"),
                {"rid": rid, "old": now - 3 * 86400})

async def _run_workload(directory: str, history_runs: int, submissions: int = 60, *, seeded=False) -> dict:
    from app.engine import Engine
    from tests.support import simple_log_task, edge, start_node, end_node, log_node, method_node

    settings = build_settings(
        directory,
        worker_count=2,
        max_concurrent_runs=200,
        heartbeat_seconds=0.05,
        lease_seconds=2.0,
        response_timeout_seconds=30.0,
        run_retention_days=1,
        retention_sweep_interval_seconds=0.25,
        recovery_interval_seconds=0.5,
        scheduler_interval=3600.0,
    )
    engine = Engine(settings)
    now = time.time()
    try:
        if not seeded:
            seed_history(engine,history_runs,now)
        from sqlalchemy import event
        statements=Counter()
        @event.listens_for(engine.db.engine,"before_cursor_execute")
        def count_sql(conn,cursor,statement,params,context,many):
            statements[statement.strip().split()[0].upper()]+=1
        with engine.db.read() as conn:
            plans={name:[r[-1] for r in conn.execute(text("EXPLAIN QUERY PLAN "+query),params)]
                   for name,query,params in (("retention",OLDEST_SQL,{"cut":now-86400}),("page",PAGE_SQL,{"offset":0}))}
            pragmas={key:conn.exec_driver_sql("PRAGMA "+key).scalar() for key in ("journal_mode","busy_timeout","synchronous","foreign_keys")}
        # Idle SSE session owned by a long-lived claimed job (not counted with bench runs).
        engine.task_service.create_task(simple_log_task("idle_sse"))
        engine.task_service.publish("idle_sse", "1.0.0")
        idle_run = engine.run_service.create_run_from_task("idle_sse", "1.0.0", {})["run"]["run_id"]
        idle_job = engine.backend.claim_job("producer", 3600)
        assert idle_job is not None
        out = {"body_mode": "sse", "meta": {"options": {}}}
        with engine.db.transaction() as conn:
            engine.backend.streams.open(conn, {"run_id": idle_run, "trigger_ref": "route"}, out, now)

        engine.task_service.create_task(simple_log_task("bench"))
        engine.task_service.publish("bench", "1.0.0")
        engine.task_service.create_task({
            "task_id": "slow", "name": "slow", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "nodes": [start_node(),
                      method_node("delay", "core.delay", inputs={"seconds": 0.3}),
                      end_node()],
            "edges": [edge("start", "delay"), edge("delay", "end")],
        })
        engine.task_service.publish("slow", "1.0.0")

        claim_times: list[float] = []
        submit_times: list[float] = []
        list_times: list[float] = []
        renewals: dict[str, list[float]] = {}
        errors: list[dict] = []
        lock = threading.Lock()
        original_claim = engine.backend.claim_job
        original_renew = engine.backend.renew_lease
        original_create = engine.run_service.create_run_from_task
        original_list = engine.run_service.list_runs

        claims=[]
        lost=[]
        original_lost=engine.backend._lease_lost
        def lease_lost(job,message):
            lost.append(job.job_id)
            return original_lost(job,message)
        engine.backend._lease_lost=lease_lost

        def timed_claim(worker_id, lease_seconds):
            started = time.monotonic()
            try:
                job=original_claim(worker_id, lease_seconds)
                if job:
                    claims.append(job.job_id)
                return job
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append({"op": "claim", "error": type(exc).__name__, "message": str(exc)[:200]})
                raise
            finally:
                with lock:
                    claim_times.append((time.monotonic() - started) * 1000)

        def timed_renew(job_id, worker_id, lease_version, lease_seconds):
            stamp = time.monotonic()
            ok=original_renew(job_id, worker_id, lease_version, lease_seconds)
            with lock:
                if ok:
                    renewals.setdefault(job_id, []).append(stamp)
                else:
                    lost.append(job_id)
            return ok

        def timed_create(*args, **kwargs):
            started = time.monotonic()
            try:
                return original_create(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append({"op": "submit", "error": type(exc).__name__, "message": str(exc)[:200]})
                raise
            finally:
                with lock:
                    submit_times.append((time.monotonic() - started) * 1000)

        def timed_list(*args, **kwargs):
            started = time.monotonic()
            try:
                return original_list(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append({"op": "list", "error": type(exc).__name__, "message": str(exc)[:200]})
                raise
            finally:
                with lock:
                    list_times.append((time.monotonic() - started) * 1000)

        engine.backend.claim_job = timed_claim
        engine.backend.renew_lease = timed_renew
        engine.run_service.create_run_from_task = timed_create
        engine.run_service.list_runs = timed_list

        await engine.startup()
        engine.db.timings.reset()
        timing_samples: dict[str, list[dict]] = {"transaction": [], "read": []}
        original_record = engine.db.timings.record

        def record_spy(operation, **values):
            with lock:
                timing_samples.setdefault(operation, []).append(values)
            original_record(operation, **values)

        engine.db.timings.record = record_spy
        wal_before = wal_bytes(engine.db.path)
        started_at = time.monotonic()

        created_ids: list[str] = []
        for _ in range(2):
            await asyncio.to_thread(original_create, "slow", "1.0.0", {})

        async def submitter(index: int):
            for i in range(submissions // 4):
                try:
                    result = await asyncio.to_thread(
                        timed_create, "bench", "1.0.0", {"n": index * 100 + i})
                    with lock:
                        created_ids.append(result["run"]["run_id"])
                except Exception:
                    pass

        async def lister():
            while time.monotonic() - started_at < 2.2:
                try:
                    await asyncio.to_thread(timed_list, page=1, page_size=20)
                except Exception:
                    pass
                await asyncio.sleep(0.02)

        # Keep the idle SSE session alive across sweeps while traffic runs.
        workers = [asyncio.create_task(submitter(i)) for i in range(4)]
        listing = asyncio.create_task(lister())
        await asyncio.gather(*workers)
        await listing

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with engine.db.read() as conn:
                active = conn.scalar(text(
                    "SELECT count(*) FROM runs WHERE task_id='bench'"
                    " AND status IN ('pending','running','waiting','cancelling')"))
            if active == 0:
                break
            await asyncio.sleep(0.05)

        elapsed = time.monotonic() - started_at
        wal_after = wal_bytes(engine.db.path)
        timings = engine.db.timing_stats()
        maintenance = engine.maintenance_status()
        recovery_counts = dict(engine.backend.recovery_counts)
        with engine.db.read() as conn:
            slow_ids=conn.exec_driver_sql("SELECT job_id FROM execution_jobs JOIN runs USING(run_id) WHERE runs.task_id='slow' AND node_id='delay'").scalars().all()
            events=conn.exec_driver_sql("SELECT e.run_id FROM execution_events e JOIN runs r USING(run_id) WHERE r.task_id='bench' AND event_type='RUN_SUCCEEDED'").scalars().all()
            statuses = dict(conn.execute(text(
                "SELECT status,count(*) FROM runs WHERE task_id='bench' GROUP BY status")).all())
            succeeded_events = conn.scalar(text(
                "SELECT count(*) FROM execution_events e JOIN runs r ON r.run_id=e.run_id"
                " WHERE r.task_id='bench' AND e.event_type='RUN_SUCCEEDED'"))
            expired_left = conn.scalar(text(
                "SELECT count(*) FROM runs WHERE run_id LIKE 'expired%'"))
            stream_state = conn.execute(text(
                "SELECT state FROM stream_sessions WHERE run_id=:rid"), {"rid": idle_run}).first()
            order_ids = [row[0] for row in conn.execute(text(
                "SELECT run_id FROM runs WHERE task_id='bench' ORDER BY created_at DESC, run_id DESC")).all()]
            page_ids = []
            for page in range(1, (len(order_ids) + 19) // 20 + 1):
                result = original_list(page=page, page_size=20, filters={"task_id": "bench"})
                page_ids.extend(item["run_id"] for item in result["items"])
            total_reported = original_list(page=1, page_size=20,
                                           filters={"task_id": "bench"})["total"]
        heartbeat_delays = []
        for jid in slow_ids:
            stamps=renewals.get(jid,[])
            for a, b in zip(stamps, stamps[1:]):
                heartbeat_delays.append(max(0.0, (b - a - 0.05) * 1000))

        lock_waits = [max(0.0, row.get("lock_wait_ms", 0.0))
                      for row in timing_samples.get("transaction", [])]
        transaction_totals = [max(0.0, row.get("total_ms", 0.0))
                              for row in timing_samples.get("transaction", [])]
        read_totals = [max(0.0, row.get("total_ms", 0.0))
                       for row in timing_samples.get("read", [])]

        claimed = [value for value in claim_times if value >= 0]

        result = {
            "workload": {
                "history_runs": history_runs,
                "seeded_expired_runs": 60,
                "submitted_bench_runs": len(created_ids),
                "workers": 2,
                "submitter_tasks": 4,
                "list_interval_seconds": 0.02,
                "elapsed_seconds": round(elapsed, 3),
                "idle_sse": True,
                "retention_days": 1,
            },
            "raw":dict(submit=submit_times,claim=claimed,list=list_times,renewals=renewals,delay_jobs=slow_ids,
                       heartbeat=heartbeat_delays,wait=lock_waits,hold=[r["total_ms"]-r["lock_wait_ms"]-r["enqueue_ms"] for r in timing_samples["transaction"]],
                       claims=claims,lost=lost,submitted=created_ids,events=events),
            "sql":dict(statements),"plans":plans,"pragmas":pragmas,
            "submission": pct(submit_times),
            "claim": pct(claimed),
            "list_api": pct(list_times),
            "heartbeat_delay_ms": {"samples": len(heartbeat_delays),
                                   **pct(heartbeat_delays)},
            "lock_wait_ms": {
                "transactions": pct(lock_waits),
                "transaction_totals": pct(transaction_totals),
                "read_totals": pct(read_totals),
                "snapshot": {k: (round(v, 3) if isinstance(v, float) else v)
                             for k, v in timings.get("transaction", {}).items()},
                "reads": {k: (round(v, 3) if isinstance(v, float) else v)
                          for k, v in timings.get("read", {}).items()},
            },
            "busy_errors": errors,
            "wal_bytes": {"before": wal_before, "after": wal_after},
            "peak_rss_bytes": rss_bytes(),
            "recovery": recovery_counts,
            "maintenance": {
                name: {"failures": state["failures"], "last_success": state["last_success_at"] is not None,
                       "last_duration_ms": state["last_duration_ms"]}
                for name, state in maintenance["tasks"].items()
            },
            "outcome": {
                "statuses": statuses,
                "run_succeeded_events": succeeded_events,
                "expired_runs_remaining": expired_left,
                "idle_sse_state": stream_state[0] if stream_state else None,
                "duplicate_claims": len(claims) - len(set(claims)),
                "pagination": {
                    "total_reported": total_reported,
                    "paged": len(page_ids),
                    "unique": len(set(page_ids)),
                    "matches_snapshot_order": page_ids == order_ids,
                },
            },
        }
        await engine.shutdown()
        return result
    finally:
        try:
            engine.db.dispose()
        except Exception:
            pass


def stage3_workload() -> dict:
    cases = {}
    for label, history in (("empty", 0), ("typical", 1000), ("large", 50000)):
        with tempfile.TemporaryDirectory() as directory:
            try:
                cases[label] = asyncio.run(_run_workload(directory, history))
            except Exception as exc:  # noqa: BLE001
                cases[label] = {"error": type(exc).__name__, "message": str(exc)[:400]}
    return {
        "note": "baseline and candidate share the same machine, database copy, worker count"
                " and request mix; baseline comparisons for query plans are measured in r12_r13",
        "cases": cases,
    }


def main() -> None:
    import logging
    from app.core.logging import setup_logging
    setup_logging("WARNING")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().handlers = [handler]
    sections = {
        "environment": {
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "peak_rss_bytes": rss_bytes(),
        },
        "r11_lock_split": r11_lock_split,
        "r12_r13_plans": r12_r13_plans,
        "r14_recovery": r14_recovery,
        "r16_business_budget": r16_business_budget,
        "p2_stats": p2_stats,
        "p6_replay": p6_replay,
        "p7_catalog": p7_catalog,
        "p8_plan_simulation": p8_plan_simulation,
        "stage3_workload": stage3_workload,
    }
    output = {}
    selected = sys.argv[1:] or list(sections)
    for name in selected:
        fn = sections[name]
        started = time.perf_counter()
        try:
            output[name] = fn() if callable(fn) else fn
        except Exception as exc:  # noqa: BLE001
            output[name] = {"error": type(exc).__name__, "message": str(exc)[:600]}
        output.setdefault("_elapsed_ms", {})[name] = round((time.perf_counter() - started) * 1000, 1)
        print(json.dumps({name: output[name], "_elapsed_ms": {name: output["_elapsed_ms"][name]}},
                         indent=2, default=str), file=sys.stderr, flush=True)
    print(json.dumps(output, indent=2, default=str))


if __name__ == "__main__":
    main()
