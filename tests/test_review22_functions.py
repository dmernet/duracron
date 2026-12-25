"""Deterministic Function replay and catalog checks for review 22 (G21, P6, P7)."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.errors import EngineError
from app.functions.language import Evaluation
from app.functions.registry import CACHE, NeedValue, outside_transaction, resolve, snapshot
from app.plugins.backend import FunctionCall
from app.task_engine.expressions import resolve_value
from support import (
    edge,
    end_node,
    log_node,
    method_node,
    poll_run,
    publish,
    start_node,
    start_run,
    upload_plugin,
    zip_bytes,
)


def function_plugin(plugin_id, function_id, source, *, version="1.0.0"):
    function = dict(
        function_id=function_id,
        version=version,
        entrypoint="functions:run",
        parameters=[],
        errors=[], examples=[dict(args=[], result="ok")], return_schema={"type": "string"},
    )
    manifest = dict(
        manifest_version=2,
        name=plugin_id,
        plugin_id=plugin_id,
        version=version,
        engine_api_version="^1.0",
        functions=[function],
    )
    return zip_bytes(
        {
            "manifest.json": json.dumps(manifest),
            "__init__.py": "",
            "functions.py": source,
        }
    )


class RecordingBackend:
    def __init__(self, value="ok", on_call=None):
        self.calls = []
        self.value = value
        self.on_call = on_call

    def evaluate_function(self, call: FunctionCall):
        assert isinstance(call, FunctionCall)
        assert isinstance(call.args, tuple)
        self.calls.append(call)
        if self.on_call is not None:
            self.on_call(call)
        return self.value


class Host:
    def __init__(self, backend):
        self.registry = SimpleNamespace(_plugin_provider=SimpleNamespace(backend=backend))
        self.passes = 0

    @outside_transaction
    def resolve_many(self, root, inputs):
        self.passes += 1
        return resolve_value(inputs, root)


def make_root(binding, *, cancelled=None, budget=100000, instant=1704067200.0):
    evaluation = Evaluation(
        {"expression_language": "dc1", "expression_timezone": "UTC",
         "_bindings": {binding["function_id"]: binding}},
        instant,
        cancelled,
    )
    evaluation.budget = budget
    return {"input": {}, "_dc1": evaluation}


BINDING = dict(function_id="test.fn", version="1.0.0", provider_id="test",
               provider_version="1.0.0", provider_type="plugin")


def test_function_call_contract_fields():
    backend = RecordingBackend()
    host = Host(backend)
    root = make_root(BINDING, cancelled=lambda: False)
    assert host.resolve_many(root, {"one": "${test.fn()}"}) == {"one": "ok"}
    assert len(backend.calls) == 1
    call = backend.calls[0]
    assert call.binding == BINDING
    assert call.args == ()
    assert call.metadata == {"expression_language": "dc1"}
    assert call.remaining_budget is not None and call.remaining_budget > 0
    assert call.cancelled is not None and call.cancelled() is False
    assert host.passes == 2  # miss pass, then cached replay


def test_sibling_calls_resolve_in_one_replay_pass():
    backend = RecordingBackend()
    host = Host(backend)
    root = make_root(BINDING)
    inputs = {f"k{i}": "${test.fn()}" for i in range(100)}
    assert host.resolve_many(root, inputs) == {f"k{i}": "ok" for i in range(100)}
    assert host.passes == 2
    assert len(backend.calls) == 1  # identical typed arguments share one evaluation


def test_cancellation_mid_scan_stops_provider_calls():
    cancelled = [False]

    def flip(call):
        cancelled[0] = True

    backend = RecordingBackend(on_call=flip)
    host = Host(backend)
    root = make_root(BINDING, cancelled=lambda: cancelled[0])
    with pytest.raises(EngineError) as error:
        host.resolve_many(root, {"a": "${test.fn()}", "b": "${test.fn()}"})
    assert error.value.code == "RUN_CANCELLED"
    assert len(backend.calls) == 1


def test_budget_exhaustion_before_allocations():
    backend = RecordingBackend()
    host = Host(backend)
    root = make_root(BINDING, budget=0)
    with pytest.raises(EngineError) as error:
        host.resolve_many(root, {"a": "${test.fn()}"})
    assert error.value.code == "EXPRESSION_LIMIT_EXCEEDED"
    assert backend.calls == []


def test_failing_function_in_untaken_branch_is_not_called(api):
    client = api.client
    r = upload_plugin(client, function_plugin("boom", "boom.fail",
                                              "def run():\n    raise RuntimeError('must not run')\n"))
    assert r.status_code == 201, r.text
    assert client.post("/plugins/boom/versions/1.0.0/enable").status_code == 200
    task = {
        "task_id": "branch_fn",
        "name": "branch_fn",
        "version": "1.0.0",
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "input_schema": {"type": "object", "properties": {"take": {"type": "boolean"}}},
        "settings": {"expression_language": "dc1"},
        "nodes": [
            start_node(),
            {"node_id": "check", "node_type": "condition.if", "config": {"expression": "${input.take}"}},
            method_node("bad", "core.log", inputs={"message": "${boom.fail()}"}),
            method_node("good", "core.log", inputs={"message": "safe"}),
            end_node(),
        ],
        "edges": [
            edge("start", "check"),
            edge("check", "bad", "true"),
            edge("check", "good", "false"),
            edge("bad", "end"),
            edge("good", "end"),
        ],
    }
    publish(client, task)
    rid = start_run(client, "branch_fn", input_data={"take": False})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    # Control: taking the branch surfaces the function failure.
    rid = start_run(client, "branch_fn", input_data={"take": True})["run"]["run_id"]
    failed = poll_run(client, rid)
    assert failed["status"] == "failed", failed


def test_disabled_pin_and_missing_exact_version(api):
    client, engine = api.client, api.engine
    r = upload_plugin(client, function_plugin("pinfn", "pinfn.echo",
                                              "def run():\n    return 'v1'\n"))
    assert r.status_code == 201, r.text
    assert client.post("/plugins/pinfn/versions/1.0.0/enable").status_code == 200
    task = {
        "task_id": "pin_task",
        "name": "pin_task",
        "version": "1.0.0",
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "settings": {"expression_language": "dc1"},
        "nodes": [
            start_node(),
            method_node("use", "core.log", inputs={"message": "${pinfn.echo()}"}),
            end_node(),
        ],
        "edges": [edge("start", "use"), edge("use", "end")],
    }
    publish(client, task)
    assert client.post("/plugins/pinfn/versions/1.0.0/disable").status_code == 200
    r = client.post("/tasks/pin_task/versions/1.0.0/run", json={"input": {}})
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "FUNCTION_DISABLED"
    assert client.post("/plugins/pinfn/versions/1.0.0/enable").status_code == 200
    rid = start_run(client, "pin_task")["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    # Missing exact version requested by a pin fails validation, never substitutes latest.
    bad = json.loads(json.dumps(task))
    bad["task_id"] = "pin_missing"
    bad["settings"]["function_versions"] = {"pinfn.echo": "2.0.0"}
    r = client.post("/tasks", json=bad)
    assert r.status_code == 201, r.text
    r = client.post("/tasks/pin_missing/versions/1.0.0/publish")
    assert r.status_code == 422 and r.json()["error"]["code"] == "FUNCTION_NOT_FOUND", r.text


def test_snapshot_reads_only_requested_provider_versions(api):
    client, engine = api.client, api.engine
    for plugin_id, fid in (("alpha", "alpha.echo"), ("beta", "beta.echo")):
        r = upload_plugin(client, function_plugin(plugin_id, fid,
                                                  "def run():\n    return 'x'\n"))
        assert r.status_code == 201, r.text
        assert client.post(f"/plugins/{plugin_id}/versions/1.0.0/enable").status_code == 200
    task = {
        "task_id": "alpha_only",
        "name": "alpha_only",
        "version": "1.0.0",
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "settings": {"expression_language": "dc1"},
        "nodes": [
            start_node(),
            method_node("use", "core.log", inputs={"message": "${alpha.echo()}"}),
            end_node(),
        ],
        "edges": [edge("start", "use"), edge("use", "end")],
    }
    publish(client, task)
    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE plugin_versions SET manifest_json='{broken'"
            " WHERE plugin_id='beta' AND version='1.0.0'"))
    with engine.db.read() as conn:
        rows = snapshot(conn, "alpha_only", "1.0.0")
    assert [row["function_id"] for row in rows] == ["alpha.echo"]
    from app.functions.registry import catalog
    with pytest.raises(json.JSONDecodeError):
        with engine.db.read() as conn:
            list(catalog(conn))


def test_catalog_pagination_tracks_lifecycle(api):
    client = api.client
    for plugin_id, fid in (("pag1", "pag1.echo"), ("pag2", "pag2.echo")):
        r = upload_plugin(client, function_plugin(plugin_id, fid,
                                                  "def run():\n    return 'x'\n"))
        assert r.status_code == 201, r.text
        assert client.post(f"/plugins/{plugin_id}/versions/1.0.0/enable").status_code == 200
    first = client.get("/api/v1/functions?page=1&page_size=500").json()["data"]
    total = first["total"]
    assert total >= 2
    ids = {(item["function_id"], item["provider_id"]) for item in first["items"]}
    assert ("pag1.echo", "pag1") in ids and ("pag2.echo", "pag2") in ids
    # Page boundaries stay stable and exhaustive.
    page_size = 5
    seen = []
    page = 1
    while True:
        data = client.get(f"/api/v1/functions?page={page}&page_size={page_size}").json()["data"]
        assert data["total"] == total
        seen.extend((i["function_id"], i["version"], i["provider_id"], i["provider_version"])
                    for i in data["items"])
        if len(seen) >= total or not data["items"]:
            break
        page += 1
    assert len(seen) == total and len(set(seen)) == total
    assert client.post("/plugins/pag1/versions/1.0.0/disable").status_code == 200
    row = client.get("/api/v1/functions/pag1.echo/versions/1.0.0").json()["data"]
    assert row["status"] == "disabled"
    assert client.delete("/plugins/pag2/versions/1.0.0").status_code == 200
    after = client.get("/api/v1/functions?page=1&page_size=500").json()["data"]
    assert after["total"] == total - 1
    assert all(item["provider_id"] != "pag2" for item in after["items"])


class FakeHooks:
    def __init__(self):
        self.clock = 1700000000.0
        self.executions = {}
        self.events = []

    def now(self):
        self.clock += 10.0
        return self.clock

    def record_execution(self, **kwargs):
        eid = f"e{len(self.executions)}"
        self.executions[eid] = dict(kwargs)
        return eid

    def update_execution(self, eid, **kwargs):
        self.executions[eid].update(kwargs)

    def enqueue_job(self, **kwargs):
        return f"j{len(self.executions)}"

    def event(self, event_type, node_id, data=None):
        self.events.append((event_type, node_id, data))


def test_node_start_instant_is_frozen_per_logical_execution():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.executor.engine import FlowEngine, new_execution_state
    from app.task_engine.parser import parse_definition

    raw = {
        "task_id": "clock_task",
        "name": "clock_task",
        "version": "1.0.0",
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "settings": {"expression_language": "dc1", "expression_clock": "node_start"},
        "nodes": [
            start_node(),
            {"node_id": "loop", "node_type": "loop", "config": {
                "mode": "for_each", "collection": [1, 2], "max_iterations": 5,
            }},
            log_node("step", "${now().format('YYYY-MM-DD HH:mm:ss')}"),
            end_node(),
        ],
        "edges": [
            edge("start", "loop"),
            edge("loop", "step", "body", "in"),
            edge("step", "loop", "out", "body_return"),
            edge("loop", "end", "done", "in"),
        ],
    }
    defn = parse_definition(raw)
    flow = FlowEngine()
    state = new_execution_state("run_clock")
    hooks = FakeHooks()
    run_ctx = {"run_id": "run_clock", "input": {}, "run_start": 1700000000.0,
               "bindings": {}, "dc1": {**defn.settings, "_bindings": {}}}
    flow.start_run(defn, state, hooks, run_ctx)

    def step_starts():
        return {k: v for k, v in state["node_starts"].items() if "'step'" in k}

    def step_executions():
        return [e for e in hooks.executions.values() if e.get("node_id") == "step"]

    starts = step_starts()
    assert len(starts) == 1
    first_instant = next(iter(starts.values()))
    first_message = step_executions()[0]["input"]["message"]
    assert first_message == datetime.fromtimestamp(first_instant, ZoneInfo("UTC")).strftime(
        "%Y-%m-%d %H:%M:%S")

    # Retry and cold restart re-enter the same logical node with a moved clock: the
    # persisted instant is reused and no additional node_start entry is created.
    before = hooks.clock
    token = next(iter(state["tokens"].values()))
    token["next_node_id"] = "step"
    token["status"] = "active"
    flow.advance(defn, state, token["token_id"], hooks, run_ctx)
    assert hooks.clock > before
    assert step_starts() == starts
    assert step_executions()[-1]["input"]["message"] == first_message
    assert len(step_executions()) == 2

    # Completing the leaf advances to the next loop iteration with a distinct capture.
    token = next(iter(state["tokens"].values()))
    flow.on_leaf_success(defn, state, token["waiting_execution_id"], "step", "ok",
                         hooks, run_ctx)
    starts = step_starts()
    assert len(starts) == 2
    assert len(set(starts.values())) == 2
    assert first_instant in starts.values()
    second_instant = next(v for v in starts.values() if v != first_instant)
    assert second_instant > first_instant
    messages = [e["input"]["message"] for e in step_executions()]
    assert messages[-1] == datetime.fromtimestamp(second_instant, ZoneInfo("UTC")).strftime(
        "%Y-%m-%d %H:%M:%S")
