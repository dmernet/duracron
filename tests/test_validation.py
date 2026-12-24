"""Task definition validation (draft + publish graph checks) via the management API."""
from __future__ import annotations

import copy

from support import (
    edge,
    end_node,
    log_node,
    method_node,
    publish,
    simple_log_task,
    start_node,
)


def _codes(resp) -> set[str]:
    assert resp.status_code == 422, f"expected 422, got {resp.status_code}: {resp.text}"
    body = resp.json()
    assert body["success"] is False and body["error"]["code"] == "TASK_VALIDATION_ERROR"
    return {d.get("code") for d in body["error"]["details"]}


def _draft_codes(client, task) -> set[str]:
    return _codes(client.post("/tasks", json=task))


def _create_draft(client, task):
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, r.text


def _publish_codes(client, task_id: str, version: str = "1.0.0") -> set[str]:
    return _codes(client.post(f"/tasks/{task_id}/versions/{version}/publish"))


# ---------------------------------------------------------------------------
# Draft validation
# ---------------------------------------------------------------------------
def test_draft_rejects_non_object_and_missing_fields(client):
    r = client.post("/tasks", json=[1, 2, 3])
    assert r.status_code == 422 and r.json()["error"]["code"] == "TASK_VALIDATION_ERROR"
    assert "INVALID_TYPE" in _codes(r)

    task = simple_log_task("draft_missing")
    for key, code in [("task_id", "REQUIRED_FIELD"), ("name", "REQUIRED_FIELD"), ("version", "REQUIRED_FIELD"),
                      ("entry_node_id", "REQUIRED_FIELD"), ("nodes", "REQUIRED_FIELD"), ("edges", "REQUIRED_FIELD")]:
        t = copy.deepcopy(task)
        t.pop(key)
        assert code in _draft_codes(client, t), key


def test_draft_format_checks(client):
    task = simple_log_task("draft_fmt")
    t = copy.deepcopy(task); t["task_id"] = "bad id!"
    assert "INVALID_FORMAT" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["version"] = "v1"
    assert "INVALID_FORMAT" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["name"] = "   "
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["unexpected_top"] = 1
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["metadata"] = "nope"
    assert "INVALID_TYPE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["settings"] = {"timeout": 0}
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["settings"] = {"unknown": 1}
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["input_schema"] = {"type": "object", "required": "x"}
    assert "INVALID_SCHEMA" in _draft_codes(client, t)


def test_draft_trigger_types(client):
    task = simple_log_task("tt_task")
    t = copy.deepcopy(task); t["trigger_types"] = []
    assert "INVALID_TYPE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["trigger_types"] = ["api", "carrier-pigeon"]
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["trigger_types"] = ["api", "api"]
    assert "INVALID_VALUE" in _draft_codes(client, t)


def test_draft_node_structure(client):
    task = simple_log_task("node_struct")
    t = copy.deepcopy(task); t["nodes"].append({"node_id": "start", "node_type": "start", "config": {}})
    assert "DUPLICATE_NODE_ID" in _draft_codes(client, t)

    t = copy.deepcopy(task); t["nodes"][1]["node_type"] = "magic"
    assert "UNKNOWN_NODE_TYPE" in _draft_codes(client, t)

    t = copy.deepcopy(task); t["nodes"][1]["node_id"] = "1bad"
    assert "INVALID_FORMAT" in _draft_codes(client, t)

    t = copy.deepcopy(task); del t["nodes"][1]["config"]
    assert "REQUIRED_FIELD" in _draft_codes(client, t)

    t = copy.deepcopy(task); t["nodes"][1]["config"]["weird"] = 1
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)

    t = copy.deepcopy(task); t["nodes"][1]["extra"] = 1
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)

    t = copy.deepcopy(task); t["nodes"].append("not-an-object")
    assert "INVALID_TYPE" in _draft_codes(client, t)


def test_draft_method_config_rules(client):
    task = simple_log_task("method_cfg")

    # implementation details are forbidden inside Method node config
    for forbidden in ("plugin_id", "python_path", "module", "function", "handler", "provider"):
        t = copy.deepcopy(task)
        t["nodes"][1]["config"][forbidden] = "inventory"
        codes = _draft_codes(client, t)
        assert "FORBIDDEN_FIELD" in codes, forbidden

    t = copy.deepcopy(task); t["nodes"][1]["config"]["method_version"] = "1.0"
    assert "INVALID_FORMAT" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["timeout"] = -1
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["retry"] = {"max_attempts": 0}
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["retry"] = {"max_attempts": 2, "retry_on": ["business_error"]}
    assert "INVALID_VALUE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["retry"] = {"max_attempts": 2, "surprise": True}
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["inputs"] = {"data": {"$ref": "secret.path"}}
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["nodes"][1]["config"]["inputs"] = {"data": {"$ref": "input.a", "extra": 1}}
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)


def test_draft_control_node_configs(client):
    base = simple_log_task("ctrl_cfg")

    def with_node(node):
        t = copy.deepcopy(base)
        t["nodes"].insert(1, node)
        t["edges"] = [edge("start", node["node_id"])] + [
            {"source": node["node_id"], "source_port": p, "target": "log1", "target_port": "in"}
            for p in (node.get("_ports") or ["out"])
        ] + [edge("log1", "end")]
        node.pop("_ports", None)
        return t

    # IF without expression
    t = with_node({"node_id": "cond", "node_type": "condition.if", "config": {}, "_ports": ["true", "false"]})
    assert "REQUIRED_FIELD" in _draft_codes(client, t)
    # IF with invalid operator
    t = with_node({"node_id": "cond", "node_type": "condition.if", "_ports": ["true", "false"],
                   "config": {"expression": {"operator": "eval", "left": 1, "right": 2}}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)
    # IF binary operator missing right / extra key
    t = with_node({"node_id": "cond", "node_type": "condition.if", "_ports": ["true", "false"],
                   "config": {"expression": {"operator": "eq", "left": 1}}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)
    t = with_node({"node_id": "cond", "node_type": "condition.if", "_ports": ["true", "false"],
                   "config": {"expression": {"operator": "eq", "left": 1, "right": 1, "bogus": 2}}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)

    # CASE: duplicate case_id and reserved default
    t = with_node({"node_id": "cs", "node_type": "condition.case", "_ports": ["a", "default"],
                   "config": {"expression": {"$ref": "input.x"},
                              "cases": [{"case_id": "a", "operator": "eq", "value": 1},
                                        {"case_id": "a", "operator": "eq", "value": 2}]}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)
    t = with_node({"node_id": "cs", "node_type": "condition.case", "_ports": ["default"],
                   "config": {"expression": {"$ref": "input.x"},
                              "cases": [{"case_id": "default", "operator": "eq", "value": 1}]}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)
    t = with_node({"node_id": "cs", "node_type": "condition.case", "_ports": ["default"],
                   "config": {"expression": {"$ref": "input.x"}, "cases": [], "default": True}})
    assert "EXPRESSION_INVALID" in _draft_codes(client, t)

    # Loop: mode must be for_each, max_iterations required
    t = with_node({"node_id": "lp", "node_type": "loop", "_ports": ["body", "done"],
                   "config": {"mode": "while", "collection": {"$ref": "input.items"}, "max_iterations": 5}})
    assert "UNSUPPORTED_VALUE" in _draft_codes(client, t)
    t = with_node({"node_id": "lp", "node_type": "loop", "_ports": ["body", "done"],
                   "config": {"mode": "for_each", "collection": {"$ref": "input.items"}}})
    assert "REQUIRED_FIELD" in _draft_codes(client, t)

    # Parallel: needs >= 2 branches
    t = with_node({"node_id": "par", "node_type": "parallel", "_ports": ["only"],
                   "config": {"branches": [{"branch_id": "only", "entry_node_id": "log1"}]}})
    assert "INVALID_VALUE" in _draft_codes(client, t)

    # Subflow: invalid task id
    t = with_node({"node_id": "sub", "node_type": "subflow",
                   "config": {"task_id": "bad id", "task_version": "1.0.0"}})
    assert "INVALID_FORMAT" in _draft_codes(client, t)

    # Response: invalid status code
    t = with_node({"node_id": "resp", "node_type": "response", "config": {"status_code": 999}})
    assert "INVALID_VALUE" in _draft_codes(client, t)

    # End output_mapping must be an object
    t = copy.deepcopy(base); t["nodes"][2]["config"] = {"output_mapping": "x"}
    assert "INVALID_TYPE" in _draft_codes(client, t)


def test_draft_edges_checks(client):
    task = simple_log_task("edge_checks")
    t = copy.deepcopy(task); t["edges"].append(edge("log1", "end"))
    assert "DUPLICATE_EDGE" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["edges"].append(edge("log1", "ghost"))
    assert "UNKNOWN_NODE_REF" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["edges"].append({"source": "log1", "target": "end", "bogus": 1})
    assert "UNKNOWN_FIELD" in _draft_codes(client, t)
    t = copy.deepcopy(task); t["edges"] = "nope"
    assert "INVALID_TYPE" in _draft_codes(client, t)


# ---------------------------------------------------------------------------
# Publish-level graph validation
# ---------------------------------------------------------------------------
def test_publish_start_and_entry_rules(client):
    _create_draft(client, simple_log_task("pub_start"))
    t = simple_log_task("pub_start")
    t["entry_node_id"] = "log1"  # entry must point at start
    r = client.put("/tasks/pub_start/versions/1.0.0", json=t)
    assert r.status_code == 200
    assert "ENTRY_NODE_INVALID" in _publish_codes(client, "pub_start")

    # two start nodes
    t = simple_log_task("pub_two_starts")
    t["nodes"].append({"node_id": "start2", "node_type": "start", "config": {}})
    _create_draft(client, t)
    codes = _publish_codes(client, "pub_two_starts")
    assert "MULTIPLE_START_NODES" in codes


def test_publish_outlet_ports_and_unreachable(client):
    # IF requires both true and false outlets
    t = simple_log_task("pub_if")
    t["nodes"].insert(1, {"node_id": "check", "node_type": "condition.if",
                          "config": {"expression": {"operator": "eq", "left": 1, "right": 1}}})
    t["edges"] = [edge("start", "check"), edge("check", "log1", "true"), edge("log1", "end")]
    _create_draft(client, t)
    assert "MISSING_OUTLET" in _publish_codes(client, "pub_if")

    # duplicate outgoing edge on the same port
    t2 = copy.deepcopy(t)
    t2["task_id"] = "pub_if_dup"
    t2["nodes"].append(log_node("log2", "2"))
    t2["edges"] = [edge("start", "check"), edge("check", "log1", "true"), edge("check", "log1", "false"),
                   edge("check", "log2", "true"), edge("log1", "end"), edge("log2", "end")]
    _create_draft(client, t2)
    assert "DUPLICATE_OUTLET" in _publish_codes(client, "pub_if_dup")

    # invalid source port
    t3 = copy.deepcopy(t)
    t3["task_id"] = "pub_bad_port"
    t3["edges"] = [edge("start", "check"), edge("check", "log1", "true"), edge("check", "log1", "false"),
                   edge("check", "log1", "maybe"), edge("log1", "end")]
    _create_draft(client, t3)
    assert "INVALID_PORT" in _publish_codes(client, "pub_bad_port")

    # unreachable node
    t4 = simple_log_task("pub_unreach")
    t4["nodes"].append(log_node("orphan", "never"))
    _create_draft(client, t4)
    assert "UNREACHABLE_NODE" in _publish_codes(client, "pub_unreach")

    # end node cannot accept anything but target_port 'in'
    t5 = simple_log_task("pub_tport")
    t5["edges"] = [edge("start", "log1"), {"source": "log1", "source_port": "out", "target": "end", "target_port": "other"}]
    _create_draft(client, t5)
    assert "INVALID_TARGET_PORT" in _publish_codes(client, "pub_tport")


def test_publish_rejects_uncontrolled_cycles(client):
    t = simple_log_task("pub_cycle")
    t["nodes"].append(log_node("second", "second"))
    t["edges"] = [edge("start", "log1"), edge("log1", "second"), edge("second", "log1"), edge("second", "end")]
    _create_draft(client, t)
    codes = _publish_codes(client, "pub_cycle")
    assert "BACK_EDGE_NOT_ALLOWED" in codes


def test_publish_loop_rules(client):
    # loop body must return via body_return
    t = {
        "task_id": "pub_loop_no_return", "name": "loop", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "lp", "node_type": "loop",
             "config": {"mode": "for_each", "collection": {"$ref": "input.items"}, "max_iterations": 5}},
            log_node("body", "b"),
            end_node(),
        ],
        "edges": [edge("start", "lp"), edge("lp", "body", "body"), edge("body", "lp"),  # wrong target_port
                  edge("lp", "end", "done")],
    }
    _create_draft(client, t)
    codes = _publish_codes(client, "pub_loop_no_return")
    assert "LOOP_BODY_NO_RETURN" in codes

    # end inside loop body is rejected
    t2 = copy.deepcopy(t)
    t2["task_id"] = "pub_loop_end"
    t2["nodes"] = [start_node(),
                   {"node_id": "lp", "node_type": "loop",
                    "config": {"mode": "for_each", "collection": {"$ref": "input.items"}, "max_iterations": 5}},
                   log_node("body", "b"), end_node("end"), end_node("end_loop")]
    t2["edges"] = [edge("start", "lp"), edge("lp", "body", "body"),
                   edge("body", "lp", "out", "body_return"),
                   edge("body", "end"), edge("lp", "end_loop", "done")]
    _create_draft(client, t2)
    codes = _publish_codes(client, "pub_loop_end")
    assert "END_IN_CONTROL_SCOPE" in codes or "SCOPE_ESCAPE" in codes


def test_publish_parallel_rules(client):
    def join_node():
        return {"node_id": "join", "node_type": "parallel.join",
                "config": {"parallel_id": "par", "wait_policy": "all"}}

    def par_node():
        return {"node_id": "par", "node_type": "parallel",
                "config": {"branches": [{"branch_id": "a", "entry_node_id": "na"},
                                        {"branch_id": "b", "entry_node_id": "nb"}],
                           "failure_policy": "continue"}}

    def make(task_id, nodes, edges):
        return {"task_id": task_id, "name": "p", "version": "1.0.0", "entry_node_id": "start",
                "trigger_types": ["api"], "nodes": nodes, "edges": edges}

    # no join at all
    t = make("pub_par_nojoin",
             [start_node(), par_node(), log_node("na"), log_node("nb"), end_node()],
             [edge("start", "par"), edge("par", "na", "a"), edge("par", "nb", "b"),
              edge("na", "end"), edge("nb", "end")])
    _create_draft(client, t)
    assert "PARALLEL_JOIN_MISSING" in _publish_codes(client, "pub_par_nojoin")

    # join exists but one branch does not reach it
    nodes = [start_node(), par_node(), log_node("na"), log_node("nb"), join_node(), end_node()]
    edges = [edge("start", "par"), edge("par", "na", "a"), edge("par", "nb", "b"),
             edge("na", "join", "out", "a"), edge("nb", "end"), edge("join", "end")]
    _create_draft(client, make("pub_par_noentry", nodes, edges))
    assert "BRANCH_NOT_JOINED" in _publish_codes(client, "pub_par_noentry")

    # edge to the join with an unknown target_port
    edges3 = [edge("start", "par"), edge("par", "na", "a"), edge("par", "nb", "b"),
              edge("na", "join", "out", "zzz"), edge("nb", "join", "out", "b"), edge("join", "end")]
    _create_draft(client, make("pub_par_badport", nodes, edges3))
    codes3 = _publish_codes(client, "pub_par_badport")
    assert "INVALID_TARGET_PORT" in codes3

    # end inside a branch is rejected
    nodes4 = [start_node(), par_node(), log_node("na"), log_node("nb"), join_node(), end_node("end_a"), end_node()]
    edges4 = [edge("start", "par"), edge("par", "na", "a"), edge("par", "nb", "b"),
              edge("na", "end_a"), edge("nb", "join", "out", "b"), edge("join", "end")]
    _create_draft(client, make("pub_par_end", nodes4, edges4))
    codes4 = _publish_codes(client, "pub_par_end")
    assert "END_IN_CONTROL_SCOPE" in codes4


def test_publish_response_trigger_consistency(client):
    t = {
        "task_id": "pub_resp_sched", "name": "r", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["schedule"],
        "nodes": [start_node(),
                  {"node_id": "respond", "node_type": "response", "config": {"status_code": 200, "body": {}}},
                  end_node()],
        "edges": [edge("start", "respond"), edge("respond", "end")],
    }
    _create_draft(client, t)
    codes = _publish_codes(client, "pub_resp_sched")
    assert "RESPONSE_NODE_REQUIRES_HTTP_TRIGGER" in codes


def test_publish_method_availability(client):
    t = simple_log_task("pub_method_missing")
    t["nodes"][1]["config"]["method_id"] = "nope.method"
    _create_draft(client, t)
    assert "METHOD_NOT_FOUND" in _publish_codes(client, "pub_method_missing")

    t2 = simple_log_task("pub_method_ver")
    t2["nodes"][1]["config"]["method_version"] = "9.9.9"
    _create_draft(client, t2)
    assert "METHOD_VERSION_NOT_FOUND" in _publish_codes(client, "pub_method_ver")


def test_publish_subflow_references_and_cycles(client):
    def subflow_task(task_id, target_id, target_version="1.0.0", **extra):
        cfg = {"task_id": target_id, "task_version": target_version}
        cfg.update(extra)
        return {
            "task_id": task_id, "name": "sub", "version": "1.0.0", "entry_node_id": "start",
            "trigger_types": ["api", "subflow"],
            "nodes": [start_node(), {"node_id": "sub", "node_type": "subflow", "config": cfg}, end_node()],
            "edges": [edge("start", "sub"), edge("sub", "end")],
        }

    # missing task version
    _create_draft(client, subflow_task("sf_missing", "ghost_task"))
    assert "TASK_VERSION_NOT_FOUND" in _publish_codes(client, "sf_missing")

    # draft (unpublished) version referenced
    draft_child = simple_log_task("sf_draft_child", trigger_types=["subflow", "api"])
    _create_draft(client, draft_child)
    _create_draft(client, subflow_task("sf_ref_draft", "sf_draft_child"))
    assert "TASK_VERSION_NOT_PUBLISHED" in _publish_codes(client, "sf_ref_draft")

    # self recursion
    _create_draft(client, subflow_task("sf_self", "sf_self"))
    assert "SUBFLOW_CYCLE_DETECTED" in _publish_codes(client, "sf_self")

    # cycle A -> B -> A : B is published referencing A? To create a cycle at validation
    # time, publish A first with a valid target, then create B -> A, publish B, then create A2 -> B.
    leaf = simple_log_task("sf_leaf", trigger_types=["subflow", "api"])
    publish(client, leaf)
    b = subflow_task("sf_b", "sf_leaf")
    _create_draft(client, b)
    assert client.post("/tasks/sf_b/versions/1.0.0/publish").status_code == 200

    # 3-level chain: grandchild -> child -> leaf
    c = subflow_task("sf_c", "sf_b")
    _create_draft(client, c)
    assert client.post("/tasks/sf_c/versions/1.0.0/publish").status_code == 200
    # depth limit: settings.max_execution_depth=1 means sf_c (calls sf_b which calls sf_leaf) exceeds
    deep = subflow_task("sf_deep", "sf_c")
    deep["settings"] = {"max_execution_depth": 1}
    _create_draft(client, deep)
    assert "SUBFLOW_DEPTH_EXCEEDED" in _publish_codes(client, "sf_deep")

    # A -> B where B already published and we then alter... cycles are caught by the chain walk:
    # make sf_c reference itself indirectly: create "sf_cyc_a" -> sf_c is fine. Now create a
    # version of sf_leaf that calls sf_c -> cycle leaf -> c -> b -> leaf
    leaf_v2 = subflow_task("sf_leaf", "sf_c")
    leaf_v2["version"] = "2.0.0"
    leaf_v2["settings"] = {"max_execution_depth": 10}
    _create_draft(client, leaf_v2)
    assert "SUBFLOW_CYCLE_DETECTED" in _publish_codes(client, "sf_leaf", "2.0.0")
