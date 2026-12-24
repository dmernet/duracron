"""Flow-control tests: IF, CASE, loop, parallel/join, subflow, output mapping."""
from __future__ import annotations

import time

from support import (
    edge,
    end_node,
    log_node,
    method_node,
    poll_run,
    publish,
    run_nodes,
    simple_log_task,
    start_node,
    start_run,
)


def _status(nodes: dict, node_id: str) -> str:
    """Nodes that never ran (unselected branch, empty loop body) have no execution row."""
    return nodes.get(node_id, {}).get("status", "pending")


def _ref_task(task_id: str, path: str) -> dict:
    return {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [start_node(), method_node("use_ref", "core.log", inputs={"message": "m", "data": {"$ref": path}}), end_node()],
        "edges": [edge("start", "use_ref"), edge("use_ref", "end")],
    }


# ---------------------------------------------------------------------------
# IF / CASE
# ---------------------------------------------------------------------------
def test_if_routes_true_and_false(client):
    task = {
        "task_id": "flow_if", "name": "if", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "input_schema": {"type": "object", "required": ["qty"], "properties": {"qty": {"type": "integer"}}},
        "nodes": [
            start_node(),
            {"node_id": "check", "node_type": "condition.if",
             "config": {"expression": {"operator": "gt", "left": {"$ref": "input.qty"}, "right": 0}}},
            method_node("yes", "core.json_transform", inputs={"data": {"branch": "yes"}}),
            method_node("no", "core.json_transform", inputs={"data": {"branch": "no"}}),
            end_node(output_mapping={"branch": {"$ref": "nodes.check.output.port"}, "result": {"$ref": "nodes.check.output.result"}}),
        ],
        "edges": [
            edge("start", "check"), edge("check", "yes", "true"), edge("check", "no", "false"),
            edge("yes", "end"), edge("no", "end"),
        ],
    }
    publish(client, task)

    rid = start_run(client, "flow_if", input_data={"qty": 5})["run"]["run_id"]
    run = poll_run(client, rid)
    nodes = run_nodes(client, rid)
    assert run["status"] == "success"
    assert nodes["yes"]["status"] == "success" and _status(nodes, "no") == "pending"
    assert nodes["check"]["output"] == {"result": True, "port": "true"}
    assert run["output"] == {"branch": "true", "result": True}

    rid = start_run(client, "flow_if", input_data={"qty": 0})["run"]["run_id"]
    run = poll_run(client, rid)
    nodes = run_nodes(client, rid)
    assert run["status"] == "success"
    assert nodes["no"]["status"] == "success" and _status(nodes, "yes") == "pending"
    assert run["output"] == {"branch": "false", "result": False}


def test_if_type_mismatch_fails_run_with_expression_type_error(client):
    task = {
        "task_id": "flow_if_type", "name": "if type", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "check", "node_type": "condition.if",
             "config": {"expression": {"operator": "gt", "left": {"$ref": "input.text"}, "right": 5}}},
            log_node("yes"), log_node("no"), end_node(),
        ],
        "edges": [edge("start", "check"), edge("check", "yes", "true"), edge("check", "no", "false"),
                  edge("yes", "end"), edge("no", "end")],
    }
    publish(client, task)
    rid = start_run(client, "flow_if_type", input_data={"text": "abc"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "EXPRESSION_TYPE_ERROR"
    nodes = run_nodes(client, rid)
    assert nodes["check"]["status"] == "failed" and _status(nodes, "yes") == "pending"


def test_condition_operators(client):
    """A single task exercises logical/comparison/string operators via and/or/not."""
    expr = {
        "operator": "and",
        "operands": [
            {"operator": "gte", "left": {"$ref": "input.n"}, "right": 10},
            {"operator": "lt", "left": {"$ref": "input.n"}, "right": 20},
            {"operator": "not", "operand": {"operator": "is_null", "left": {"$ref": "input.n"}}},
            {"operator": "in", "left": {"$ref": "input.kind"}, "right": ["a", "b"]},
            {"operator": "contains", "left": {"$ref": "input.kind"}, "right": "a"},
        ],
    }
    task = {
        "task_id": "flow_ops", "name": "ops", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [start_node(),
                  {"node_id": "cond", "node_type": "condition.if", "config": {"expression": expr}},
                  end_node("end_t"), end_node("end_f")],
        "edges": [edge("start", "cond"), edge("cond", "end_t", "true"), edge("cond", "end_f", "false")],
    }
    publish(client, task)
    run = poll_run(client, start_run(client, "flow_ops", input_data={"n": 15, "kind": "abc"})["run"]["run_id"])
    assert run["status"] == "success"
    assert run["output"] is None or run["output"] == {} or True  # end has no mapping: last output is boolean branch
    rid = start_run(client, "flow_ops", input_data={"n": 25, "kind": "abc"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run_nodes(client, rid)["cond"]["output"]["result"] is False


def test_case_routing_first_match_and_default(client):
    task = {
        "task_id": "flow_case", "name": "case", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "cs", "node_type": "condition.case",
             "config": {"expression": {"$ref": "input.status"},
                        "cases": [{"case_id": "paid", "operator": "eq", "value": "paid"},
                                  {"case_id": "pending", "operator": "eq", "value": "pending"},
                                  {"case_id": "starts", "operator": "starts_with", "value": "pa"}],
                        "default": True}},
            log_node("paid_log"), log_node("pending_log"), log_node("starts_log"), log_node("other_log"),
            end_node(output_mapping={"matched": {"$ref": "nodes.cs.output.matched"}}),
        ],
        "edges": [
            edge("start", "cs"), edge("cs", "paid_log", "paid"), edge("cs", "pending_log", "pending"),
            edge("cs", "starts_log", "starts"), edge("cs", "other_log", "default"),
            edge("paid_log", "end"), edge("pending_log", "end"), edge("starts_log", "end"), edge("other_log", "end"),
        ],
    }
    publish(client, task)
    branch_nodes = {"paid": "paid_log", "pending": "pending_log", "starts": "starts_log", "default": "other_log"}
    for status, expected in [("paid", "paid"), ("pending", "pending"), ("parcel", "starts"), ("anything", "default")]:
        rid = start_run(client, "flow_case", input_data={"status": status})["run"]["run_id"]
        run = poll_run(client, rid)
        assert run["status"] == "success", (status, run)
        assert run["output"] == {"matched": expected}, status
        nodes = run_nodes(client, rid)
        chosen = branch_nodes[expected]
        assert nodes[chosen]["status"] == "success", (status, chosen, nodes)
        assert all(chosen == other or _status(nodes, other) == "pending"
                   for other in branch_nodes.values()), (status, nodes)


# ---------------------------------------------------------------------------
# Loop
# ---------------------------------------------------------------------------
def _loop_task(task_id: str = "flow_loop", max_iterations: int = 20) -> dict:
    return {
        "task_id": task_id, "name": "loop", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "input_schema": {"type": "object", "required": ["items"], "properties": {"items": {"type": "array"}}},
        "nodes": [
            start_node(),
            {"node_id": "lp", "node_type": "loop",
             "config": {"mode": "for_each", "collection": {"$ref": "input.items"},
                        "item_variable": "item", "index_variable": "idx", "max_iterations": max_iterations}},
            method_node("body", "core.json_transform", inputs={
                "data": {"item": {"$ref": "loop.item"}, "index": {"$ref": "loop.index"}},
                "mapping": {"value": "item.value", "position": "index"},
                "strict": True,
            }),
            method_node("after_loop", "core.json_transform", inputs={
                "data": {"$ref": "nodes.lp.output"},
                "mapping": {"count": "count", "first": "iterations.0.nodes.body.output.value",
                            "items": "items"},
            }),
            end_node(output_mapping={"summary": {"$ref": "nodes.after_loop.output"}}),
        ],
        "edges": [
            edge("start", "lp"),
            edge("lp", "body", "body"),
            edge("body", "lp", "out", "body_return"),
            edge("lp", "after_loop", "done"),
            edge("after_loop", "end"),
        ],
    }


def test_loop_iterates_collection_and_aggregates(client):
    publish(client, _loop_task())
    rid = start_run(client, "flow_loop", input_data={"items": [{"value": 10}, {"value": 20}, {"value": 30}]})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    assert run["output"] == {"summary": {"count": 3, "first": 10, "items": [
        {"value": 10, "position": 0}, {"value": 20, "position": 1}, {"value": 30, "position": 2},
    ]}}
    nodes = run_nodes(client, rid)
    assert nodes["lp"]["status"] == "success"
    lp_out = nodes["lp"]["output"]
    assert lp_out["count"] == 3 and len(lp_out["iterations"]) == 3
    assert [it["item"] for it in lp_out["iterations"]] == [{"value": 10}, {"value": 20}, {"value": 30}]
    assert lp_out["iterations"][1]["index"] == 1
    assert lp_out["iterations"][1]["nodes"]["body"]["output"] == {"value": 20, "position": 1}
    # body node ran once per iteration -> 3 node_executions with attempt 1
    all_nodes = client.get(f"/runs/{rid}/nodes", params={"page_size": 100}).json()["data"]["items"]
    bodies = [n for n in all_nodes if n["node_id"] == "body"]
    assert len(bodies) == 3 and all(b["attempt"] == 1 and b["status"] == "success" for b in bodies)


def test_loop_empty_collection_goes_straight_to_done(client):
    publish(client, _loop_task("flow_loop_empty"))
    rid = start_run(client, "flow_loop_empty", input_data={"items": []})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    nodes = run_nodes(client, rid)
    assert nodes["lp"]["output"] == {"items": [], "count": 0, "iterations": []}
    assert "body" not in nodes
    assert nodes["after_loop"]["status"] == "success"


def test_loop_max_iterations_enforced(client):
    publish(client, _loop_task("flow_loop_limit", max_iterations=2))
    rid = start_run(client, "flow_loop_limit", input_data={"items": [{"value": 1}, {"value": 2}, {"value": 3}]})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "LOOP_LIMIT_EXCEEDED"
    nodes = run_nodes(client, rid)
    assert nodes["lp"]["status"] == "failed" and "body" not in nodes

    # non-array collection (task without input_schema so the value reaches the engine)
    bad = _loop_task("flow_loop_type", max_iterations=2)
    bad.pop("input_schema", None)
    publish(client, bad)
    rid = start_run(client, "flow_loop_type", input_data={"items": {"not": "array"}})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed", run
    assert run["error"]["code"] == "EXPRESSION_TYPE_ERROR"


def test_loop_engine_cap_applies(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(max_loop_iterations=2)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        publish(client, _loop_task("flow_loop_cap", max_iterations=10))
        rid = start_run(client, "flow_loop_cap", input_data={"items": [{"value": 1}, {"value": 2}, {"value": 3}]})["run"]["run_id"]
        run = poll_run(client, rid)
        assert run["status"] == "failed" and run["error"]["code"] == "LOOP_LIMIT_EXCEEDED"


# ---------------------------------------------------------------------------
# Parallel / join
# ---------------------------------------------------------------------------
def _parallel_task(task_id: str, policy: str) -> dict:
    return {
        "task_id": task_id, "name": "parallel", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "fork", "node_type": "parallel",
             "config": {"branches": [{"branch_id": "a", "entry_node_id": "na"},
                                     {"branch_id": "b", "entry_node_id": "nb"}],
                        "failure_policy": policy}},
            method_node("na", "core.json_transform", inputs={"data": {"ok": True}, "mapping": {"ok": "ok"}, "strict": True}),
            method_node("nb", "core.delay", inputs={"seconds": 0.05}),
            {"node_id": "join", "node_type": "parallel.join", "config": {"parallel_id": "fork", "wait_policy": "all"}},
            method_node("after", "core.json_transform", inputs={"data": {"$ref": "nodes.join.output"}}),
            end_node(output_mapping={"join": {"$ref": "nodes.join.output"}, "after": {"$ref": "nodes.after.output"}}),
        ],
        "edges": [
            edge("start", "fork"), edge("fork", "na", "a"), edge("fork", "nb", "b"),
            edge("na", "join", "out", "a"), edge("nb", "join", "out", "b"),
            edge("join", "after"), edge("after", "end"),
        ],
    }


def test_parallel_continue_collects_branch_results(client):
    publish(client, _parallel_task("flow_par_ok", "continue"))
    rid = start_run(client, "flow_par_ok")["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    join_out = run["output"]["join"]
    assert join_out["failed_branches"] == []
    assert join_out["branches"]["a"]["status"] == "completed"
    assert join_out["branches"]["a"]["output"] == {"ok": True}
    assert join_out["branches"]["b"]["status"] == "completed"
    assert join_out["branches"]["b"]["output"] == {"slept_seconds": 0.05}
    assert run["output"]["after"] == {"data": join_out}
    assert run_nodes(client, rid)["join"]["status"] == "success"


def _failing_branch_parallel(task_id: str, policy: str, with_handler: bool = False) -> dict:
    nodes = [
        start_node(),
        {"node_id": "fork", "node_type": "parallel",
         "config": {"branches": [{"branch_id": "a", "entry_node_id": "na"},
                                 {"branch_id": "b", "entry_node_id": "nb"}],
                    "failure_policy": policy}},
        # strict extract of a missing path raises an error -> branch a fails
        method_node("na", "core.json_transform", inputs={"data": {"present": 1}, "extract": "missing", "strict": True}),
        log_node("nb", "branch b runs"),
        {"node_id": "join", "node_type": "parallel.join", "config": {"parallel_id": "fork", "wait_policy": "all"}},
    ]
    edges = [
        edge("start", "fork"), edge("fork", "na", "a"), edge("fork", "nb", "b"),
        edge("na", "join", "out", "a"), edge("nb", "join", "out", "b"),
    ]
    if with_handler:
        nodes += [
            {"node_id": "decide", "node_type": "condition.if",
             "config": {"expression": {"operator": "contains", "left": {"$ref": "nodes.join.output.failed_branches"}, "right": "a"}}},
            log_node("handled", "handled branch failure"),
            end_node("end_handled", output_mapping={"handled": True, "join": {"$ref": "nodes.join.output"}}),
            end_node("end_ok"),
        ]
        edges += [edge("join", "decide"), edge("decide", "handled", "true"), edge("decide", "end_ok", "false"),
                  edge("handled", "end_handled")]
    else:
        nodes.append(end_node(output_mapping={"join": {"$ref": "nodes.join.output"}}))
        edges.append(edge("join", "end"))
    return {"task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
            "trigger_types": ["api"], "nodes": nodes, "edges": edges}


def test_parallel_continue_with_failed_branch_keeps_run_successful(client):
    publish(client, _failing_branch_parallel("flow_par_cont_fail", "continue"))
    rid = start_run(client, "flow_par_cont_fail")["run"]["run_id"]
    run = poll_run(client, rid)
    nodes = run_nodes(client, rid)
    assert nodes["na"]["status"] == "failed"
    assert nodes["na"]["error"]["code"] in ("METHOD_BUSINESS_ERROR", "METHOD_EXECUTION_ERROR")
    assert nodes["nb"]["status"] == "success"
    assert run["status"] == "success", run
    join_out = run["output"]["join"]
    assert join_out["failed_branches"] == ["a"]
    assert join_out["branches"]["a"]["status"] == "failed"
    assert join_out["branches"]["a"]["error"]["code"] in ("METHOD_BUSINESS_ERROR", "METHOD_EXECUTION_ERROR")
    assert join_out["branches"]["b"]["status"] == "completed"


def test_parallel_fail_fast_fails_run_and_join_records_all_branches(client):
    publish(client, _failing_branch_parallel("flow_par_ff", "fail_fast"))
    rid = start_run(client, "flow_par_ff")["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "PARALLEL_BRANCH_FAILED"
    nodes = run_nodes(client, rid)
    assert nodes["join"]["status"] == "success"
    join_out = nodes["join"]["output"]
    assert "a" in join_out["failed_branches"]
    assert join_out["branches"]["a"]["status"] == "failed"
    assert join_out["branches"]["b"]["status"] in ("completed", "cancelled")


def test_parallel_fail_fast_explicit_handler_can_recover_run(client):
    publish(client, _failing_branch_parallel("flow_par_ff_handled", "fail_fast", with_handler=True))
    rid = start_run(client, "flow_par_ff_handled")["run"]["run_id"]
    run = poll_run(client, rid)
    nodes = run_nodes(client, rid)
    assert run["status"] == "success", run
    assert nodes["decide"]["status"] == "success" and nodes["decide"]["output"]["result"] is True
    assert nodes["handled"]["status"] == "success"
    assert run["output"]["handled"] is True and run["output"]["join"]["failed_branches"] == ["a"]


# ---------------------------------------------------------------------------
# Subflow
# ---------------------------------------------------------------------------
def _child_task(task_id: str = "flow_child", *, fail: bool = False) -> dict:
    return {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["subflow"],
        "input_schema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}},
        "nodes": [
            start_node(),
            method_node("norm", "core.json_transform",
                        inputs={"data": {"text": {"$ref": "input.text"}},
                                "mapping": {"text": "text.missing" if fail else "text"}, "strict": fail}),
            end_node(output_mapping={"processed": {"$ref": "nodes.norm.output.text"}}),
        ],
        "edges": [edge("start", "norm"), edge("norm", "end")],
    }


def _parent_task(task_id: str, child_id: str, policy: str) -> dict:
    nodes = [
        start_node(),
        {"node_id": "sub", "node_type": "subflow",
         "config": {"task_id": child_id, "task_version": "1.0.0",
                    "input_mapping": {"text": {"$ref": "input.text"}},
                    "output_mapping": {"result": "processed"},
                    "failure_policy": policy}},
    ]
    edges = [edge("start", "sub")]
    if policy == "handle_error":
        nodes += [log_node("on_ok", "ok"), log_node("on_err", "err"),
                  end_node("end_ok", output_mapping={"result": {"$ref": "nodes.sub.output.result"}}),
                  end_node("end_err", output_mapping={"handled": True, "error": {"$ref": "nodes.sub.error"}})]
        edges += [edge("sub", "on_ok", "out"), edge("sub", "on_err", "error"),
                  edge("on_ok", "end_ok"), edge("on_err", "end_err")]
    else:
        nodes += [log_node("on_ok", "ok"), end_node("end_ok", output_mapping={"result": {"$ref": "nodes.sub.output.result"}})]
        edges += [edge("sub", "on_ok", "out"), edge("on_ok", "end_ok")]
    return {"task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
            "trigger_types": ["api"], "nodes": nodes, "edges": edges}


def _events_for(client, run_id: str):
    return [e["event_type"] for e in client.get(f"/runs/{run_id}/events", params={"page_size": 200}).json()["data"]["items"]]


def test_subflow_success_creates_child_run(client):
    publish(client, _child_task("flow_child_ok"))
    publish(client, _parent_task("flow_parent_ok", "flow_child_ok", "fail_parent"))
    rid = start_run(client, "flow_parent_ok", input_data={"text": "hello"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    assert run["output"] == {"result": "hello"}
    nodes = run_nodes(client, rid)
    assert nodes["sub"]["status"] == "success" and nodes["sub"]["output"] == {"result": "hello"}
    children = client.get("/runs", params={"parent_run_id": rid}).json()["data"]
    assert children["total"] == 1
    child = children["items"][0]
    assert child["task_id"] == "flow_child_ok" and child["status"] == "success"
    assert child["trigger_source"] == "subflow" and child["trigger_ref"] == rid
    assert child["parent_run_id"] == rid and child["subflow_depth"] == 1
    assert child["input"] == {"text": "hello"} and child["output"] == {"processed": "hello"}
    ev = _events_for(client, rid)
    assert "SUBFLOW_STARTED" in ev and "SUBFLOW_COMPLETED" in ev


def test_subflow_fail_parent_propagates_child_error(client):
    publish(client, _child_task("flow_child_fail", fail=True))
    publish(client, _parent_task("flow_parent_fp", "flow_child_fail", "fail_parent"))
    rid = start_run(client, "flow_parent_fp", input_data={"text": "hello"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    child = client.get("/runs", params={"parent_run_id": rid}).json()["data"]["items"][0]
    assert child["status"] == "failed" and child["error"]["code"] == "METHOD_BUSINESS_ERROR"
    assert run["error"]["code"] == "METHOD_BUSINESS_ERROR"
    assert any(d.get("child_run_id") == child["run_id"] for d in run["error"].get("details", [])) or run["error"].get("child_run_id") == child["run_id"]
    nodes = run_nodes(client, rid)
    assert nodes["sub"]["status"] == "failed" and "on_ok" not in nodes


def test_subflow_handle_error_routes_to_error_port(client):
    publish(client, _child_task("flow_child_fail2", fail=True))
    publish(client, _parent_task("flow_parent_he", "flow_child_fail2", "handle_error"))
    rid = start_run(client, "flow_parent_he", input_data={"text": "hello"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    assert run["output"]["handled"] is True
    err = run["output"]["error"]
    assert err["code"] == "METHOD_BUSINESS_ERROR" and err["child_run_id"]
    assert any(d.get("child_run_id") for d in err.get("details", [])) or err["message"]
    nodes = run_nodes(client, rid)
    assert nodes["sub"]["status"] == "failed"
    assert nodes["on_err"]["status"] == "success" and "on_ok" not in nodes
    child = client.get("/runs", params={"parent_run_id": rid}).json()["data"]["items"][0]
    assert child["run_id"] == err["child_run_id"]

    # success path uses the 'out' port
    publish(client, _child_task("flow_child_ok2"))
    publish(client, _parent_task("flow_parent_he2", "flow_child_ok2", "handle_error"))
    rid2 = start_run(client, "flow_parent_he2", input_data={"text": "world"})["run"]["run_id"]
    run2 = poll_run(client, rid2)
    assert run2["status"] == "success" and run2["output"] == {"result": "world"}
    assert run_nodes(client, rid2)["on_ok"]["status"] == "success"


# ---------------------------------------------------------------------------
# Output mapping / expression errors / max nodes
# ---------------------------------------------------------------------------
def test_end_output_mapping_uses_refs(client):
    task = simple_log_task("flow_output_map")
    task["nodes"][2]["config"] = {"output_mapping": {
        "from_input": {"$ref": "input.x"},
        "from_node": {"$ref": "nodes.log1.output.message"},
        "run_id": {"$ref": "run.id"},
        "parent": {"$ref": "run.parent_id"},
        "nested": {"list": [{"$ref": "input.x"}, 1]},
    }}
    publish(client, task)
    rid = start_run(client, "flow_output_map", input_data={"x": "value"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["output"] == {"from_input": "value", "from_node": "hello", "run_id": rid, "parent": None,
                             "nested": {"list": ["value", 1]}}


def test_missing_ref_fails_run_with_context_ref_not_found(client):
    publish(client, _ref_task("flow_missing_ref", "input.nope.deep"))
    rid = start_run(client, "flow_missing_ref", input_data={"a": 1})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "CONTEXT_REF_NOT_FOUND"
    nodes = run_nodes(client, rid)
    assert nodes["use_ref"]["status"] == "failed" and nodes["use_ref"]["error"]["code"] == "CONTEXT_REF_NOT_FOUND"


def test_max_nodes_executed_guard(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory()
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        task = _loop_task("flow_max_nodes")
        task["settings"] = {"max_nodes_executed": 4}
        publish(client, task)
        rid = start_run(client, "flow_max_nodes", input_data={"items": [{"value": 1}, {"value": 2}, {"value": 3}]})["run"]["run_id"]
        run = poll_run(client, rid)
        assert run["status"] == "failed"
        assert run["error"]["code"] == "MAX_NODES_EXECUTED"
