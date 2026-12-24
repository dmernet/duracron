"""Tests for document 15: statistics, metrics, and run retention."""
from __future__ import annotations

from app.stats import run_retention
from tests.support import simple_log_task, poll_run, publish


def test_stats_endpoint(client):
    task = simple_log_task("stats_task")
    publish(client, task)
    r = client.get("/api/v1/stats")
    assert r.status_code == 200
    data = r.json()["data"]
    assert "runs" in data and "tasks" in data and "methods" in data
    # zero-filled status keys
    assert set(data["runs"]["by_status"].keys()) == {
        "pending", "running", "waiting", "cancelling", "success", "failed", "cancelled", "interrupted",
    }
    assert set(data["tasks"]["versions"].keys()) == {"draft", "published", "deprecated"}


def test_metrics_endpoint(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "duracron_runs_total" in body
    assert "# HELP" in body and "# TYPE" in body


def test_metrics_disabled_404(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    s = settings_factory(metrics_enabled=False)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        assert c.get("/metrics").status_code == 404
    eng.db.dispose()


def test_retention_deletes_terminal_runs(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    s = settings_factory(run_retention_days=1)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        task = simple_log_task("retention_task")
        publish(c, task)
        rid = c.post("/tasks/retention_task/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]
        assert poll_run(c, rid)["status"] == "success"
        from pathlib import Path
        aid = eng.artifact_service.store("owned.txt", b"test", run_id=rid)["artifact_id"]
        path = Path(eng.artifact_service._file_path(aid))
        assert path.is_file()
        # force finished_at far into the past
        with eng.db.transaction() as conn:
            from sqlalchemy import text
            from app.core.utils import now_ts
            conn.execute(text("UPDATE runs SET finished_at = :f WHERE run_id=:rid"),
                         {"f": now_ts() - 2 * 86400, "rid": rid})
        removed = run_retention(eng.db, eng.settings, eng.artifact_service)
        assert removed == 1
        assert not path.exists()
        assert c.get(f"/runs/{rid}").status_code == 404
    eng.db.dispose()
