"""Tests for document 14: durable waits, signals, and waiting_for reporting."""
from __future__ import annotations

import time

from tests.support import method_node, poll_run, simple_log_task


def _task_with_method(task_id, method_id, version, inputs):
    task = {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            method_node("wait1", method_id, version, inputs),
            {"node_id": "end", "node_type": "end", "config": {"output_mapping": {"result": {"$ref": "nodes.wait1.output"}}}},
        ],
        "edges": [{"source": "start", "target": "wait1"}, {"source": "wait1", "target": "end"}],
    }
    return task


def test_delay_zero_completes_immediately(client):
    task = _task_with_method("delay_zero", "core.delay", "1.1.0", {"seconds": 0})
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/delay_zero/versions/1.0.0/publish").status_code == 200
    rid = client.post("/tasks/delay_zero/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["output"]["result"]["waited_seconds"] == 0


def test_durable_delay_waits_then_succeeds(api):
    client, engine = api.client, api.engine
    task = _task_with_method("delay_wait", "core.delay", "1.1.0", {"seconds": 0.15})
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/delay_wait/versions/1.0.0/publish").status_code == 200
    rid = client.post("/tasks/delay_wait/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]

    def _waiting():
        d = client.get(f"/runs/{rid}").json()["data"]
        return d if d["status"] == "waiting" else None

    import tests.support as s
    run = s.wait_until(_waiting, message="run reaches waiting")
    assert run["waiting_reason"] == "delay"
    assert run["waiting_for"][0]["kind"] == "delay"
    # wait for deadline then process due waits
    time.sleep(0.2)
    engine.backend.process_due_waits()
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["output"]["result"]["waited_seconds"] == 0.15


def test_wait_for_signal_then_deliver(api):
    client, engine = api.client, api.engine
    task = _task_with_method("signal_wait", "core.wait_for_signal", "1.0.0",
                             {"signal_name": "go", "timeout_seconds": 60})
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/signal_wait/versions/1.0.0/publish").status_code == 200
    rid = client.post("/tasks/signal_wait/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]

    import tests.support as s
    run = s.wait_until(lambda: (client.get(f"/runs/{rid}").json()["data"]) if
                       client.get(f"/runs/{rid}").json()["data"]["status"] == "waiting" else None,
                       message="run waiting for signal")
    assert run["waiting_for"][0]["kind"] == "signal"
    assert run["waiting_for"][0]["signal_name"] == "go"
    # signal not expected for wrong name
    r = client.post(f"/api/v1/runs/{rid}/signals", json={"signal_name": "other"})
    assert r.status_code == 409
    # deliver the correct signal
    r = client.post(f"/api/v1/runs/{rid}/signals", json={"signal_name": "go", "payload": {"x": 1}})
    assert r.status_code == 200
    assert r.json()["data"]["delivered"] is True
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["output"]["result"]["payload"] == {"x": 1}


def test_signal_timeout(api):
    client, engine = api.client, api.engine
    task = _task_with_method("signal_timeout", "core.wait_for_signal", "1.0.0",
                             {"signal_name": "never", "timeout_seconds": 1})
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/signal_timeout/versions/1.0.0/publish").status_code == 200
    rid = client.post("/tasks/signal_timeout/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]
    import tests.support as s
    s.wait_until(lambda: (client.get(f"/runs/{rid}").json()["data"]) if
                 client.get(f"/runs/{rid}").json()["data"]["status"] == "waiting" else None,
                 message="run waiting")
    # force the deadline into the past and resolve
    with engine.db.transaction() as conn:
        from sqlalchemy import text
        conn.execute(text("UPDATE node_executions SET wait_deadline_at = 0 WHERE run_id=:rid"),
                     {"rid": rid})
    engine.backend.process_due_waits()
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "SIGNAL_TIMEOUT"
