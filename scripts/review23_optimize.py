"""Offline SQLite retention plan check. Stop all writers before invoking."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

QUERY = (
    "SELECT run_id FROM runs WHERE status IN ('success','failed','cancelled')"
    " AND finished_at < ? ORDER BY finished_at,run_id LIMIT 200"
)


def inspect(db, cut):
    plan = [r[-1] for r in db.execute("EXPLAIN QUERY PLAN " + QUERY, (cut,))]
    stats = []
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'").fetchone():
        stats = db.execute(
            "SELECT * FROM sqlite_stat1 WHERE tbl='runs' ORDER BY idx"
        ).fetchall()
    start = time.perf_counter_ns()
    ids = [r[0] for r in db.execute(QUERY, (cut,))]
    return {
        "plan": plan,
        "stats": stats,
        "ids": ids,
        "elapsed_ns": time.perf_counter_ns() - start,
    }


def indexed(sample):
    return any("ix_runs_retention" in p for p in sample["plan"]) and not any(
        "TEMP B-TREE" in p for p in sample["plan"]
    )


def optimize(path, cut):
    uri = Path(path).resolve().as_uri()
    report = {"query": QUERY, "cut": cut, "analyzed": False}
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db:
        report["before"] = inspect(db, cut)
        db.execute("PRAGMA analysis_limit=400")
        db.execute("PRAGMA optimize").fetchall()
        report["optimized"] = inspect(db, cut)
        if not indexed(report["optimized"]):
            db.execute("PRAGMA analysis_limit=0")
            db.execute("ANALYZE ix_runs_retention")
            report["analyzed"] = True
        report["retention_only"] = inspect(db, cut)
        report["status_analyzed"] = not indexed(report["retention_only"])
        if report["status_analyzed"]:
            db.execute("ANALYZE ix_runs_status")
        report["after"] = inspect(db, cut)
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        report["restart"] = inspect(db, cut)
    report["passed"] = all(indexed(report[k]) for k in ("after", "restart")) and all(
        report[k]["ids"] == report["before"]["ids"]
        for k in ("optimized", "retention_only", "after", "restart")
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--cut", type=float, required=True)
    args = parser.parse_args()
    report = optimize(args.database, args.cut)
    print(json.dumps(report))
    raise SystemExit(int(not report["passed"]))
