"""Run the same instrumented workload against two separate engine checkouts."""

import argparse
import asyncio
import hashlib
import json
import math
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path


def fingerprint(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        digest = hashlib.sha256()
        count = 0
        for row in db.execute("SELECT * FROM runs ORDER BY run_id"):
            digest.update(json.dumps(row, separators=(",", ":")).encode())
            count += 1
        return {"count": count, "sha256": digest.hexdigest()}


def child(root, size, fixture, seed):
    sys.path.insert(0, str(root))
    from review22_benchmark import _run_workload, build_settings, seed_history

    from app.engine import Engine

    with tempfile.TemporaryDirectory() as directory:
        settings = build_settings(directory)
        path = Path(settings.engine_db_path)
        if seed:
            engine = Engine(settings)
            seed_history(engine, size, time.time())
            engine.db.dispose()
            with closing(sqlite3.connect(path)) as db:
                assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
            shutil.copyfile(path, fixture)
            return fingerprint(fixture)
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fixture, path)
        identity = fingerprint(path)
        assert identity == fingerprint(fixture) and identity["count"] == size + 60
        result = asyncio.run(_run_workload(directory, size, seeded=True))
        result["fixture"] = identity
        return result


def metrics(r):
    raw = r["raw"]
    o = r["outcome"]
    assert len(raw["delay_jobs"]) == 2 and all(
        len(raw["renewals"][j]) >= 2 for j in raw["delay_jobs"]
    )
    assert all(
        raw[k]
        for k in ("submit", "list", "claim", "heartbeat", "wait", "hold", "claims")
    )
    assert len(set(raw["submitted"])) == len(raw["submitted"]) == 60
    assert sorted(raw["submitted"]) == sorted(raw["events"])
    assert o["statuses"] == {"success": 60} and o["idle_sse_state"] == "OPEN"
    assert not (
        o["expired_runs_remaining"]
        or o["duplicate_claims"]
        or raw["lost"]
        or r["busy_errors"]
    )
    assert o["pagination"] == {
        "paged": 60,
        "total_reported": 60,
        "unique": 60,
        "matches_snapshot_order": True,
    }
    assert r["peak_rss_bytes"] > 0 and r["sql"] and r["plans"]
    return dict(
        rss=r["peak_rss_bytes"],
        heartbeat=max(raw["heartbeat"]),
        **{
            k: sorted(raw[k])[math.ceil(0.95 * len(raw[k])) - 1]
            for k in ("submit", "list", "claim")
        },
    )


def compare(arms):
    assert all(len(arms[k]) == 6 for k in "BC")
    medians = {
        arm: {k: statistics.median(v[k] for v in values) for k in values[0]}
        for arm, values in arms.items()
    }
    checks = {
        k: v <= max(50 if k == "heartbeat" else 0, 1.2 * medians["B"][k])
        for k, v in medians["C"].items()
    }
    checks["lease"] = all(v["heartbeat"] < 1000 for v in arms["C"])
    return {"medians": medians, "checks": checks, "passed": all(checks.values())}


def main():
    if not __debug__:
        raise RuntimeError("Qualification requires assertions enabled")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    roots = {"B": a.baseline.resolve(), "C": a.candidate.resolve()}
    out = a.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {}
    for size in (0, 1000, 50000):
        fixture = out / f"{size}.db"
        arms = {"B": [], "C": []}
        failures = []

        def run(arm, label, seed=False):
            name = out / f"{size}-{label}-{arm}"
            cmd = [
                sys.executable,
                str(Path(__file__).resolve()),
                "--child",
                str(roots[arm]),
                str(size),
                str(fixture),
                str(int(seed)),
            ]
            proc = subprocess.run(cmd, cwd=roots[arm], capture_output=True)
            name.with_suffix(".stderr").write_bytes(proc.stderr)
            name.with_suffix(".json").write_bytes(proc.stdout)
            name.with_suffix(".exit").write_text(str(proc.returncode))
            proc.check_returncode()
            return json.loads(proc.stdout)

        sealed = run("B", "seed", True)
        pragmas = None
        for i in range(7):
            for arm in "BC" if i % 2 else "CB":
                try:
                    r = run(arm, i)
                    assert r["fixture"] == sealed
                    pragmas = pragmas or r["pragmas"]
                    assert pragmas == r["pragmas"]
                    m = metrics(r)
                    if i:
                        arms[arm].append(m)
                except (
                    AssertionError,
                    KeyError,
                    ValueError,
                    subprocess.CalledProcessError,
                ) as exc:
                    failures.append(
                        {"arm": arm, "trial": i, "error": type(exc).__name__}
                    )
        report[size] = (
            {"passed": False, "failures": failures} if failures else compare(arms)
        )
        (out / "comparison.json").write_text(json.dumps(report, indent=2))
    return int(not all(row["passed"] for row in report.values()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        from contextlib import redirect_stdout

        with redirect_stdout(sys.stderr):
            result = child(
                Path(sys.argv[2]),
                int(sys.argv[3]),
                Path(sys.argv[4]),
                bool(int(sys.argv[5])),
            )
        print(json.dumps(result))
    else:
        sys.exit(main())
