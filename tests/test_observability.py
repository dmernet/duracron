"""Tests for document 08: observability (node logs, events, SSE)."""
from __future__ import annotations

from tests.support import log_node, poll_run, simple_log_task


def _run_log_task(client, task_id="log_obs"):
    task = simple_log_task(task_id)
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, r.text
    assert client.post(f"/tasks/{task_id}/versions/1.0.0/publish").status_code == 200
    r = client.post(f"/tasks/{task_id}/versions/1.0.0/run", json={"input": {"name": "world"}})
    return r.json()["data"]["run"]["run_id"]


def test_node_logs_captured_and_listed(client):
    run_id = _run_log_task(client)
    assert poll_run(client, run_id)["status"] == "success"
    r = client.get(f"/api/v1/runs/{run_id}/logs")
    assert r.status_code == 200
    items = r.json()["data"]["items"]
    assert items, "expected node log entries"
    assert any(i["level"] in ("debug", "info", "warn", "error") for i in items)
    assert "next_after_id" in r.json()["data"]
    # filter by level
    r = client.get(f"/api/v1/runs/{run_id}/logs", params={"level": "info"})
    assert all(i["level"] == "info" for i in r.json()["data"]["items"])


def test_run_events_cursor_shape(client):
    run_id = _run_log_task(client, "log_obs_events")
    assert poll_run(client, run_id)["status"] == "success"
    r = client.get(f"/api/v1/runs/{run_id}/events")
    assert r.status_code == 200
    data = r.json()["data"]
    assert "next_after_id" in data and "has_more" in data
    assert data["items"]
    # legacy unprefixed endpoint keeps page/pagination shape
    r = client.get(f"/runs/{run_id}/events")
    assert r.status_code == 200
    assert "page" in r.json()["data"]


def test_global_event_feed(client):
    run_id = _run_log_task(client, "log_obs_global")
    assert poll_run(client, run_id)["status"] == "success"
    r = client.get("/api/v1/events", params={"run_id": run_id})
    assert r.status_code == 200
    items = r.json()["data"]["items"]
    assert items
    assert all(i["run_id"] == run_id for i in items)
    assert all("task_id" in i and "task_version" in i for i in items)


def test_sse_events_stream(client):
    run_id = _run_log_task(client, "log_obs_sse")
    assert poll_run(client, run_id)["status"] == "success"
    body = []
    with client.stream("GET", f"/api/v1/runs/{run_id}/events/stream", params={"after_id": 0}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        for chunk in resp.iter_text():
            body.append(chunk)
    joined = "".join(body)
    assert "event:" in joined
    assert "id:" in joined


def test_missing_run_events_404(client):
    r = client.get("/api/v1/runs/nope/events")
    assert r.status_code == 404
    r = client.get("/api/v1/runs/nope/logs")
    assert r.status_code == 404
