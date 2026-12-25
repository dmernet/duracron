"""Task Engine — deterministic flow interpreter.

This module is pure in-memory logic over a JSON-serialisable ExecutionState.
It never touches the database or the job queue directly: every side effect is
requested through a ``FlowHooks`` object implemented by the Execution Backend,
so the node execution result, checkpoint, new jobs and run state are committed
in the same transaction by the backend.

State model (checkpoint):
  tokens  : logical execution threads (root thread, loop iterations, parallel branches)
  scopes  : root / loop / iteration / parallel / branch / subflow scopes
  executions : index of created node execution ids
  terminal : final run outcome once the root token completes
"""
from __future__ import annotations

from typing import Any, Optional

from app.core.errors import (
    CONTEXT_REF_NOT_FOUND,
    EXPRESSION_INVALID,
    EXPRESSION_TYPE_ERROR,
    INTERNAL_ERROR,
    LOOP_LIMIT_EXCEEDED,
    MAX_NODES_EXECUTED,
    PARALLEL_BRANCH_FAILED,
    PARALLEL_FAIL_FAST_CANCELLED,
    SUBFLOW_CYCLE_DETECTED,
    SUBFLOW_DEPTH_EXCEEDED,
    EngineError,
)
from app.executor.context import build_context_root
from app.task_engine.expressions import evaluate_case, evaluate_expression, resolve_value
from app.task_engine.parser import TaskDefinition

_UNSET = object()
TERMINAL_BRANCH_STATUSES = {"completed", "failed", "cancelled", "skipped"}
TERMINAL_TOKEN_STATUSES = {"done", "failed"}


def new_execution_state(run_id: str) -> dict:
    return {
        "format": 1,
        "run_id": run_id,
        "tokens": {},
        "scopes": {
            "root": {
                "type": "root",
                "scope_id": "root",
                "node_outputs": {},
                "node_errors": {},
                "node_status": {},
                "pending": [],
            }
        },
        "token_seq": 1,
        "scope_seq": 1,
        "executions": {},
        "total_executions": 0,
        "terminal": None,
        "end_outputs": {},
        "cancel_requested": False,
    }


def set_node_result(scope: dict, node_id: str, status: str, *, output: Any = _UNSET, error: Any = _UNSET) -> None:
    scope.setdefault("node_status", {})[node_id] = status
    if output is not _UNSET:
        scope.setdefault("node_outputs", {})[node_id] = output
    if error is not _UNSET:
        scope.setdefault("node_errors", {})[node_id] = error


def find_token_by_execution(state: dict, execution_id: str) -> Optional[dict]:
    for token in state["tokens"].values():
        if token.get("waiting_execution_id") == execution_id:
            return token
    return None


class FlowEngine:
    def __init__(self, *, max_loop_iterations: int = 1000, max_subflow_depth: int = 10,
                 default_max_nodes_executed: int = 1000) -> None:
        self.max_loop_iterations = max_loop_iterations
        self.max_subflow_depth = max_subflow_depth
        self.default_max_nodes_executed = default_max_nodes_executed

    # ------------------------------------------------------------------
    # state helpers
    # ------------------------------------------------------------------
    def _max_nodes(self, defn: TaskDefinition) -> int:
        return defn.max_nodes_executed(self.default_max_nodes_executed)

    def _current_scope(self, state: dict, token: dict) -> dict:
        return state["scopes"][token["scope_path"][-1]]

    def _next_seq(self, state: dict, key: str) -> int:
        seq = int(state.get(key, 1))
        state[key] = seq + 1
        return seq

    def _new_token(self, state: dict, scope_path: list, next_node_id: Optional[str]) -> dict:
        seq = self._next_seq(state, "token_seq")
        tid = f"tk{seq}"
        token = {
            "token_id": tid,
            "status": "active",
            "scope_path": list(scope_path),
            "next_node_id": next_node_id,
            "waiting_execution_id": None,
            "waiting_scope_id": None,
            "current_execution_id": None,
            "current_node_id": None,
            "latent_failures": [],
            "last_subflow_node_id": None,
            "last_output": None,
            "last_node_id": None,
            "pending_return": False,
            "join_scope_id": None,
            "failure": None,
        }
        state["tokens"][tid] = token
        return token

    def _add_pending(self, scope: dict, execution_id: str) -> None:
        scope.setdefault("pending", []).append(execution_id)

    @staticmethod
    def _remove_pending(scope: dict, execution_id: str) -> None:
        pending = scope.get("pending")
        if pending and execution_id in pending:
            pending.remove(execution_id)

    def _record(self, defn, state, token, node, status, hooks, *, input=None, output=None,
                error=None, started=False, completed=False, scope_key=None) -> str:
        now = hooks.now()
        skey = scope_key or "/".join(token["scope_path"])
        eid = hooks.record_execution(
            node_id=node["node_id"],
            node_type=node["node_type"],
            scope_key=skey,
            status=status,
            input=input,
            output=output,
            error=error,
            token_id=token["token_id"],
            started_at=now if started else None,
            completed_at=now if completed else None,
        )
        state["executions"][eid] = {
            "node_id": node["node_id"],
            "node_type": node["node_type"],
            "scope_key": skey,
            "token_id": token["token_id"],
            "status": status,
        }
        state["total_executions"] = int(state.get("total_executions", 0)) + 1
        return eid

    # ------------------------------------------------------------------
    # entry points
    # ------------------------------------------------------------------
    def start_run(self, defn: TaskDefinition, state: dict, hooks, run_ctx: dict) -> None:
        """Create the root token at the entry node and advance until quiescent."""
        if not state["tokens"]:
            token = self._new_token(state, ["root"], defn.entry_node_id)
            self.advance(defn, state, token["token_id"], hooks, run_ctx)

    def advance(self, defn: TaskDefinition, state: dict, token_id: str, hooks, run_ctx: dict) -> None:
        guard = 0
        while True:
            guard += 1
            if guard > 10000:
                raise EngineError(INTERNAL_ERROR, "flow advance guard exceeded")
            token = state["tokens"].get(token_id)
            if token is None or token["status"] != "active":
                return
            nid = token.get("next_node_id")
            if not nid:
                return
            if state.get("terminal") is not None:
                return
            if state.get("cancel_requested"):
                return
            node = defn.nodes[nid]
            ntype = node["node_type"]
            cfg = node.get("config") or {}
            scope = self._current_scope(state, token)

            # A branch being cancelled (fail_fast) must not start new nodes.
            if scope["type"] == "branch":
                pscope = state["scopes"][scope["parallel_scope_id"]]
                b = pscope["branches"][scope["branch_id"]]
                if b["status"] == "cancelling":
                    token["next_node_id"] = None
                    self._complete_branch(defn, state, pscope, scope, token, status="cancelled",
                                          output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
                    return

            if int(state.get("total_executions", 0)) >= self._max_nodes(defn):
                err = {
                    "code": MAX_NODES_EXECUTED,
                    "message": f"maximum node executions ({self._max_nodes(defn)}) exceeded",
                    "details": [{"max_nodes_executed": self._max_nodes(defn)}],
                }
                token["status"] = "failed"
                token["failure"] = err
                token["next_node_id"] = None
                state["terminal"] = {"status": "failed", "error": err, "output": None}
                return

            if defn.settings.get("expression_language") == "dc1":
                from app.functions.registry import frozen_value
                clock = defn.settings.get("expression_clock", "run_start")
                instant = run_ctx.get(clock)
                if clock == "node_start":
                    # The token path includes the branch and iteration; retries keep the same entry.
                    identity = (token_id, tuple(token["scope_path"]), nid)
                    starts = state.setdefault("node_starts", {})
                    key = repr(identity)
                    if key not in starts:
                        starts[key] = frozen_value((state["run_id"], identity), hooks.now)
                    instant = starts[key]
                if instant is None:
                    raise EngineError("EXPRESSION_VALUE_INVALID", "Missing expression clock context")
                run_ctx = {**run_ctx, "dc1": {**defn.settings, "_bindings": run_ctx.get("bindings", {})},
                           "instant": instant}

            if ntype == "start":
                self._record(defn, state, token, node, "success", hooks, input={}, output={}, started=True, completed=True)
                set_node_result(scope, nid, "success", output={})
                token["last_node_id"] = nid
                token["last_output"] = {}
                token["next_node_id"] = defn.out_target(nid, "out")
                continue

            if ntype == "condition.if":
                try:
                    root = build_context_root(state, token, run_ctx)
                    val = evaluate_expression(cfg.get("expression"), root)
                    if not isinstance(val, bool):
                        raise EngineError(EXPRESSION_TYPE_ERROR, "condition result must be a boolean")
                except EngineError as exc:
                    self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
                    return
                out = {"result": val, "port": "true" if val else "false"}
                self._record(defn, state, token, node, "success", hooks, input={}, output=out, started=True, completed=True)
                set_node_result(scope, nid, "success", output=out)
                # A condition node after a fail_fast parallel join acts as an explicit
                # error-handling decision point and clears the latent failure.
                if token.get("latent_failures"):
                    token["latent_failures"] = []
                token["last_node_id"] = nid
                token["last_output"] = out
                self._route(token,defn,nid,out["port"])
                continue

            if ntype == "condition.case":
                try:
                    root = build_context_root(state, token, run_ctx)
                    matched = evaluate_case(cfg, root)
                except EngineError as exc:
                    self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
                    return
                out = {"matched": matched, "port": matched}
                self._record(defn, state, token, node, "success", hooks, input={}, output=out, started=True, completed=True)
                set_node_result(scope, nid, "success", output=out)
                if token.get("latent_failures"):
                    token["latent_failures"] = []
                token["last_node_id"] = nid
                token["last_output"] = out
                self._route(token,defn,nid,matched)
                continue

            if ntype == "loop":
                try:
                    self._handle_loop(defn, state, token, node, hooks, run_ctx, scope)
                except EngineError as exc:
                    self._propagate_failure(defn,state,token,exc.to_dict(),hooks,run_ctx)
                    return
                if token["status"] != "active" or not token.get("next_node_id"):
                    return
                continue

            if ntype == "parallel":
                self._handle_parallel(defn, state, token, node, hooks, run_ctx, scope)
                return

            if ntype == "parallel.join":
                self._handle_join(defn, state, token, node, hooks, run_ctx, scope)
                if token["status"] != "active" or not token.get("next_node_id"):
                    return
                continue

            if ntype == "end":
                try:
                    root = build_context_root(state, token, run_ctx)
                    mapping = cfg.get("output_mapping")
                    if mapping is not None:
                        out = resolve_value(mapping, root)
                    else:
                        out = token.get("last_output")
                        if out is None:
                            out = {}
                except EngineError as exc:
                    self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
                    return
                self._record(defn, state, token, node, "success", hooks, input={}, output=out, started=True, completed=True)
                set_node_result(scope, nid, "success", output=out)
                token["status"] = "done"
                token["next_node_id"] = None
                token["last_node_id"] = nid
                token["last_output"] = out
                state.setdefault("end_outputs", {})[nid] = out
                self._maybe_finalize(state, token)
                return

            if ntype == "subflow":
                self._handle_subflow(defn, state, token, node, hooks, run_ctx, scope)
                return

            if state.get("skip_live_suffix") and ntype=="method":
                self._record(defn,state,token,node,"skipped",hooks,input={},output=None,started=False,completed=True)
                token["next_node_id"]=defn.out_target(nid)
                continue
            if ntype in ("method", "response"):
                self._handle_leaf(defn, state, token, node, hooks, run_ctx, scope)
                return

            raise EngineError(INTERNAL_ERROR, f"unsupported node type '{ntype}' during execution")

    # ------------------------------------------------------------------
    # control nodes
    # ------------------------------------------------------------------
    @staticmethod
    def _route(token,defn,nid,port):
        edge=defn.out_edges[(nid,port)]
        token["next_node_id"]=edge["target"]
        if edge["target_port"] in ("body_return","continue","break"):
            token["pending_return"]=edge["target_port"]

    def _handle_loop(self, defn, state, token, node, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        cfg = node.get("config") or {}
        if token.get("pending_return"):
            control=token["pending_return"]
            token["pending_return"] = False
            loop_scope_id = token["scope_path"][-2]
            iter_scope_id = token["scope_path"][-1]
            loop_scope = state["scopes"][loop_scope_id]
            iter_scope = state["scopes"][iter_scope_id]
            nodes_summary = {}
            for k, v in (iter_scope.get("node_outputs") or {}).items():
                nodes_summary[k] = {"status": iter_scope["node_status"].get(k), "output": v}
            for k, e in (iter_scope.get("node_errors") or {}).items():
                nodes_summary.setdefault(k, {"status": iter_scope["node_status"].get(k)})["error"] = e
            summary = {"index": iter_scope["index"], "item": iter_scope.get("item"), "nodes": nodes_summary}
            if cfg.get("collect",True):
                loop_scope["iterations"].append(summary)
                loop_scope["items"].append(token.get("last_output"))
            count=loop_scope["index"]+1
            root=build_context_root(state,token,run_ctx)
            updated=loop_scope.get("state",{})
            if control!="break" and cfg.get("update_state"):
                updated={**updated,**resolve_value(cfg["update_state"],root)}
            reason="break" if control=="break" else None
            if not reason and cfg["mode"]=="for_each":
                if count>=len(loop_scope["collection"]):
                    reason="exhausted"
            elif not reason:
                root=build_context_root(state,{"scope_path":loop_scope["parent_path"]},run_ctx)
                root["loop"]={"index":count,"state":updated}
                if not evaluate_expression(cfg["condition"],root):
                    reason="condition_false"
                elif count>=loop_scope["limit"]:
                    raise EngineError(LOOP_LIMIT_EXCEEDED,"Conditional loop reached its limit")
            loop_scope.update(state=updated, count=count, phase="done" if reason else "body")
            token["scope_path"]=loop_scope["parent_path"][:]
            if not cfg.get("collect",True):
                del state["scopes"][iter_scope_id]
            if reason:
                out={"items":loop_scope["items"],"count":count,"iterations":loop_scope["iterations"]}
                if loop_scope.get("extended"):
                    out.update(state=updated,exit_reason=reason)
                hooks.update_execution(loop_scope["execution_id"], status="success", output=out, completed_at=hooks.now())
                parent_scope = self._current_scope(state, token)
                set_node_result(parent_scope, nid, "success", output=out)
                token["last_node_id"] = nid
                token["last_output"] = out
                self._route(token,defn,nid,"done")
                return
            self._start_loop_iteration(state, loop_scope)
            token["next_node_id"] = loop_scope["body_entry"]
            return

        # fresh loop entry
        try:
            root = build_context_root(state, token, run_ctx)
            conditional=cfg["mode"]!="for_each"
            initial=resolve_value(cfg.get("initial_state",{}),root)
            if not isinstance(initial,dict) or not cfg.get("update_state",{}).keys()<=initial.keys():
                raise EngineError(EXPRESSION_TYPE_ERROR,"Invalid initial loop state")
            extended=conditional or bool(set(cfg)&{"collect","initial_state","update_state"}) or any(
                e["target"]==nid and e["target_port"] in ("break","continue") for e in defn.edges)
            collection=[] if conditional else resolve_value(cfg["collection"],root)
            enter=bool(collection) or conditional
            if cfg["mode"]=="while":
                root["loop"]={"index":0,"state":initial}
                enter=evaluate_expression(cfg["condition"],root)
        except EngineError as exc:
            self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
            return
        if not isinstance(collection, list):
            err = {
                "code": EXPRESSION_TYPE_ERROR,
                "message": "loop collection must resolve to an array",
                "details": [{"node_id": nid, "actual_type": type(collection).__name__}],
            }
            self._control_failure(defn, state, token, node, err, hooks, run_ctx)
            return
        effective_max = min(int(cfg.get("max_iterations") or 1), self.max_loop_iterations)
        eid = self._record(defn, state, token, node, "running", hooks,
                           input={"collection_size": len(collection), "max_iterations": effective_max},
                           started=True, completed=False)
        if len(collection) > effective_max:
            err = {
                "code": LOOP_LIMIT_EXCEEDED,
                "message": f"loop collection size {len(collection)} exceeds effective max_iterations {effective_max}",
                "details": [{"node_id": nid, "collection_size": len(collection), "max_iterations": effective_max}],
            }
            hooks.update_execution(eid, status="failed", error=err, completed_at=hooks.now())
            set_node_result(scope, nid, "failed", error=err)
            self._propagate_failure(defn, state, token, err, hooks, run_ctx)
            return
        seq = self._next_seq(state, "scope_seq")
        loop_scope_id = f"loop:{nid}#{seq}"
        loop_scope = {
            "type": "loop",
            "scope_id": loop_scope_id,
            "node_id": nid,
            "parent_path": token["scope_path"][:],
            "collection": collection,
            "conditional":conditional,"limit":effective_max,"state":initial,"extended":extended,
            "mode": cfg["mode"], "phase": "body" if enter else "done", "count": 0,
            "items": [],
            "iterations": [],
            "index": -1,
            "effective_max": effective_max,
            "execution_id": eid,
            "body_entry": defn.out_target(nid, "body"),
            "done_target": defn.out_target(nid, "done"),
            "item_variable": cfg.get("item_variable") or "item",
            "index_variable": cfg.get("index_variable") or "index",
            "token_id": token["token_id"],
            "seq": seq,
        }
        state["scopes"][loop_scope_id] = loop_scope
        if not enter:
            out = {"items": [], "count": 0, "iterations": []}
            if extended:
                out.update(state=initial,exit_reason="condition_false" if conditional else "exhausted")
            hooks.update_execution(eid, status="success", output=out, completed_at=hooks.now())
            set_node_result(scope, nid, "success", output=out)
            token["last_node_id"] = nid
            token["last_output"] = out
            self._route(token,defn,nid,"done")
            return
        self._start_loop_iteration(state, loop_scope)
        token["next_node_id"] = loop_scope["body_entry"]

    def _start_loop_iteration(self, state: dict, loop_scope: dict) -> None:
        loop_scope["index"] += 1
        idx = loop_scope["index"]
        iter_id = f"iter:{loop_scope['node_id']}#{loop_scope['seq']}:{idx}"
        state["scopes"][iter_id] = {
            "type": "iteration",
            "scope_id": iter_id,
            "loop_scope_id": loop_scope["scope_id"],
            "index": idx,
            "item": None if loop_scope.get("conditional") else loop_scope["collection"][idx],
            "node_outputs": {},
            "node_errors": {},
            "node_status": {},
            "pending": [],
        }
        token = state["tokens"][loop_scope["token_id"]]
        token["scope_path"] = loop_scope["parent_path"] + [loop_scope["scope_id"], iter_id]

    def _handle_parallel(self, defn, state, token, node, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        cfg = node.get("config") or {}
        branches_cfg = cfg.get("branches") or []
        policy = cfg.get("failure_policy") or "continue"
        join_id = defn.join_for_parallel(nid)
        seq = self._next_seq(state, "scope_seq")
        pscope_id = f"parallel:{nid}#{seq}"
        branch_ids = [b["branch_id"] for b in branches_cfg]
        out = {"branches": branch_ids}
        eid = self._record(defn, state, token, node, "success", hooks, input={}, output=out, started=True, completed=True)
        set_node_result(scope, nid, "success", output=out)
        token["last_node_id"] = nid
        token["last_output"] = out
        token["status"] = "paused"
        token["next_node_id"] = None
        pscope = {
            "type": "parallel",
            "scope_id": pscope_id,
            "node_id": nid,
            "join_node_id": join_id,
            "parent_path": token["scope_path"][:],
            "failure_policy": policy,
            "wait_policy": "all",
            "branches": {},
            "latent_failure": None,
            "join_enqueued": False,
            "execution_id": eid,
            "parent_token_id": token["token_id"],
            "seq": seq,
        }
        state["scopes"][pscope_id] = pscope
        branch_tokens = []
        for b in branches_cfg:
            bid = b["branch_id"]
            entry = b["entry_node_id"]
            bscope_id = f"branch:{pscope_id}:{bid}"
            state["scopes"][bscope_id] = {
                "type": "branch",
                "scope_id": bscope_id,
                "parallel_scope_id": pscope_id,
                "branch_id": bid,
                "node_outputs": {},
                "node_errors": {},
                "node_status": {},
                "pending": [],
            }
            bt = self._new_token(state, token["scope_path"][:] + [pscope_id, bscope_id], entry)
            pscope["branches"][bid] = {
                "status": "running",
                "token_id": bt["token_id"],
                "branch_scope_id": bscope_id,
                "entry_node_id": entry,
                "output": None,
                "error": None,
                "last_node_id": None,
            }
            hooks.event("BRANCH_STARTED", nid, {"parallel_id": nid, "branch_id": bid, "token_id": bt["token_id"]})
            branch_tokens.append(bt["token_id"])
        for bt_id in branch_tokens:
            self.advance(defn, state, bt_id, hooks, run_ctx)

    def _handle_join(self, defn, state, token, node, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        pscope_id = token.get("join_scope_id")
        token["join_scope_id"] = None
        pscope = state["scopes"].get(pscope_id) if pscope_id else None
        if pscope is None:
            err = {"code": INTERNAL_ERROR, "message": "parallel join scope missing", "details": [{"node_id": nid}]}
            self._control_failure(defn, state, token, node, err, hooks, run_ctx)
            return
        branches_out = {}
        failed = []
        for bid, b in pscope["branches"].items():
            branches_out[bid] = {"status": b["status"], "output": b.get("output"), "error": b.get("error")}
            if b["status"] == "failed":
                failed.append(bid)
        out = {
            "branches": branches_out,
            "failed_branches": failed,
            "failure_policy": pscope["failure_policy"],
        }
        self._record(defn, state, token, node, "success", hooks, input={}, output=out, started=True, completed=True)
        set_node_result(scope, nid, "success", output=out)
        token["last_node_id"] = nid
        token["last_output"] = out
        if pscope["failure_policy"] == "fail_fast" and failed:
            token.setdefault("latent_failures", []).append({
                "code": PARALLEL_BRANCH_FAILED,
                "message": f"parallel node '{pscope['node_id']}' had failed branches: {failed}",
                "details": [{"parallel_id": pscope["node_id"], "failed_branches": failed, "join_node_id": nid}],
            })
        token["next_node_id"] = defn.out_target(nid, "out")

    def _handle_subflow(self, defn, state, token, node, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        cfg = node.get("config") or {}
        policy = cfg.get("failure_policy") or "fail_parent"
        try:
            root = build_context_root(state, token, run_ctx)
            inputs = resolve_value(cfg.get("input_mapping") or {}, root)
        except EngineError as exc:
            self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
            return
        if not isinstance(inputs, dict):
            err = {"code": EXPRESSION_TYPE_ERROR, "message": "subflow input_mapping must resolve to an object", "details": []}
            self._control_failure(defn, state, token, node, err, hooks, run_ctx)
            return

        target_task = cfg.get("task_id")
        target_version = cfg.get("task_version")
        child_depth = int(run_ctx.get("subflow_depth", 0)) + 1
        max_depth = defn.max_execution_depth(self.max_subflow_depth)
        ancestors = list(run_ctx.get("ancestor_task_ids") or [])
        eid = None

        if child_depth > max_depth:
            pre_error = {
                "code": SUBFLOW_DEPTH_EXCEEDED,
                "message": f"subflow nesting depth {child_depth} exceeds allowed maximum {max_depth}",
                "details": [{"depth": child_depth, "max_depth": max_depth}],
            }
        elif target_task == defn.task_id or target_task in ancestors:
            pre_error = {
                "code": SUBFLOW_CYCLE_DETECTED,
                "message": f"subflow call cycle detected: task '{target_task}' is already in the call chain",
                "details": [{"task_id": target_task, "chain": ancestors + [defn.task_id]}],
            }
        else:
            pre_error = None

        if pre_error is not None:
            error_obj = dict(pre_error)
            error_obj.setdefault("details", [])
            error_obj["child_run_id"] = None
            eid = self._record(defn, state, token, node, "failed", hooks, input=inputs, error=error_obj, started=True, completed=True)
            self._handle_subflow_failure(defn, state, token, node, policy, error_obj, hooks, run_ctx, scope)
            return

        seq = self._next_seq(state, "scope_seq")
        scope_id = f"subflow:{nid}#{seq}"
        try:
            child_run_id = hooks.create_child_run({
                "parent_run_id": run_ctx["run_id"],
                "parent_token_id": token["token_id"],
                "parent_node_id": nid,
                "subflow_scope_id": scope_id,
                "task_id": target_task,
                "task_version": target_version,
                "input": inputs,
                "depth": child_depth,
                "ancestor_task_ids": ancestors + [defn.task_id],
            })
        except EngineError as exc:
            error_obj = exc.to_dict()
            error_obj["child_run_id"] = None
            eid = self._record(defn, state, token, node, "failed", hooks, input=inputs, error=error_obj, started=True, completed=True)
            self._handle_subflow_failure(defn, state, token, node, policy, error_obj, hooks, run_ctx, scope)
            return

        eid = self._record(defn, state, token, node, "running", hooks, input=inputs, started=True, completed=False)
        state["scopes"][scope_id] = {
            "type": "subflow",
            "scope_id": scope_id,
            "node_id": nid,
            "child_run_id": child_run_id,
            "failure_policy": policy,
            "parent_path": token["scope_path"][:],
            "parent_token_id": token["token_id"],
            "execution_id": eid,
            "input": inputs,
            "status": "waiting",
            "output": None,
            "error": None,
            "seq": seq,
        }
        token["status"] = "waiting_subflow"
        token["next_node_id"] = None
        token["waiting_scope_id"] = scope_id
        token["waiting_execution_id"] = eid
        hooks.event("SUBFLOW_STARTED", nid, {"child_run_id": child_run_id, "scope_id": scope_id, "task_id": target_task, "task_version": target_version})

    def _handle_subflow_failure(self, defn, state, token, node, policy, error_obj, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        set_node_result(scope, nid, "failed", error=error_obj)
        token["last_subflow_node_id"] = nid
        token["last_node_id"] = nid
        token["last_output"] = None
        hooks.event("SUBFLOW_COMPLETED", nid, {"child_run_id": error_obj.get("child_run_id"), "status": "failed", "error": error_obj})
        if policy == "handle_error":
            token["status"] = "active"
            token["next_node_id"] = defn.out_target(nid, "error")
            self.advance(defn, state, token["token_id"], hooks, run_ctx)
        else:
            self._propagate_failure(defn, state, token, error_obj, hooks, run_ctx)

    def _handle_leaf(self, defn, state, token, node, hooks, run_ctx, scope) -> None:
        nid = node["node_id"]
        ntype = node["node_type"]
        cfg = node.get("config") or {}
        try:
            root = build_context_root(state, token, run_ctx)
            if ntype == "method":
                node_input = resolve_value(cfg.get("inputs") or {}, root)
                if "_dc1" in root:
                    from app.functions.language import check_materialized
                    check_materialized(cfg.get("inputs") or {},node_input)
                if not isinstance(node_input, dict):
                    raise EngineError(EXPRESSION_TYPE_ERROR, "method inputs must resolve to an object")
            elif "body_mode" in cfg:
                node_input = resolve_value(cfg, root)
            else:
                sc = resolve_value(cfg.get("status_code", 200), root)
                headers = resolve_value(cfg.get("headers") if cfg.get("headers") is not None else {"Content-Type": "application/json"}, root)
                body = resolve_value(cfg.get("body", {}), root)
                if not isinstance(sc, int) or isinstance(sc, bool) or not (100 <= sc <= 599):
                    raise EngineError(EXPRESSION_INVALID, "response status_code must be an integer between 100 and 599")
                if not isinstance(headers, dict):
                    raise EngineError(EXPRESSION_TYPE_ERROR, "response headers must resolve to an object")
                node_input = {"status_code": sc, "headers": {str(k): str(v) for k, v in headers.items()}, "body": body}
        except EngineError as exc:
            self._control_failure(defn, state, token, node, exc.to_dict(), hooks, run_ctx)
            return

        eid = self._record(defn, state, token, node, "pending", hooks, input=node_input)
        max_attempts = 1
        if ntype == "method" and isinstance(cfg.get("retry"), dict):
            max_attempts = max(1, int(cfg["retry"].get("max_attempts") or 1))
        self._add_pending(scope, eid)
        hooks.enqueue_job(execution_id=eid, node_id=nid, max_attempts=max_attempts, node_type=ntype)
        token["status"] = "waiting_leaf"
        token["waiting_execution_id"] = eid
        token["current_execution_id"] = eid
        token["current_node_id"] = nid
        token["next_node_id"] = None

    # ------------------------------------------------------------------
    # leaf completion callbacks (called by the backend inside the commit tx)
    # ------------------------------------------------------------------
    def on_leaf_success(self, defn: TaskDefinition, state: dict, execution_id: str, node_id: str,
                        output: Any, hooks, run_ctx: dict, *, skipped: bool = False,
                        skipped_error: Optional[dict] = None) -> None:
        token = find_token_by_execution(state, execution_id)
        if token is None:
            return
        node = defn.nodes[node_id]
        scope = self._current_scope(state, token)
        self._remove_pending(scope, execution_id)
        if execution_id in state["executions"]:
            state["executions"][execution_id]["status"] = "skipped" if skipped else "success"
        token["status"] = "active"
        token["waiting_execution_id"] = None
        token["current_execution_id"] = None
        if skipped:
            set_node_result(scope, node_id, "skipped", output=output if output is not None else _UNSET,
                            error=skipped_error or {})
            token["last_output"] = output
        else:
            set_node_result(scope, node_id, "success", output=output)
            token["last_output"] = output
            if node["node_type"] == "subflow":
                token["last_subflow_node_id"] = node_id
        token["last_node_id"] = node_id

        if scope["type"] == "branch":
            pscope = state["scopes"][scope["parallel_scope_id"]]
            b = pscope["branches"][scope["branch_id"]]
            if b["status"] == "cancelling":
                token["next_node_id"] = None
                self._complete_branch(defn, state, pscope, scope, token, status="cancelled",
                                      output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
                return
        self._goto_successor(defn, state, token, node_id, "out", hooks, run_ctx)

    def on_leaf_failure(self, defn: TaskDefinition, state: dict, execution_id: str, node_id: str,
                        error: dict, status: str, hooks, run_ctx: dict) -> None:
        token = find_token_by_execution(state, execution_id)
        if token is None:
            return
        scope = self._current_scope(state, token)
        self._remove_pending(scope, execution_id)
        if execution_id in state["executions"]:
            state["executions"][execution_id]["status"] = status
        token["status"] = "active"
        token["waiting_execution_id"] = None
        token["current_execution_id"] = None
        token["last_node_id"] = node_id
        token["last_output"] = None
        node_status = status if status in ("failed", "timeout", "cancelled", "interrupted") else "failed"
        if status == "cancelled" and state.get("cancel_requested"):
            set_node_result(scope, node_id, "cancelled", error=error)
            token["status"] = "done"
            token["next_node_id"] = None
            return
        set_node_result(scope, node_id, node_status, error=error)
        if scope["type"] == "branch":
            pscope = state["scopes"][scope["parallel_scope_id"]]
            b = pscope["branches"][scope["branch_id"]]
            if b["status"] == "cancelling":
                token["next_node_id"] = None
                self._complete_branch(defn, state, pscope, scope, token, status="cancelled",
                                      output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
                return
        self._propagate_failure(defn, state, token, error, hooks, run_ctx)

    def _goto_successor(self, defn, state, token, node_id: str, port: str, hooks, run_ctx) -> None:
        edge = defn.out_edge(node_id, port)
        if edge is None:
            err = {"code": INTERNAL_ERROR, "message": f"missing outgoing edge for node '{node_id}' port '{port}'", "details": []}
            self._propagate_failure(defn, state, token, err, hooks, run_ctx)
            return
        target = edge["target"]
        tport = edge["target_port"]
        scope = self._current_scope(state, token)
        if scope["type"] == "branch":
            pscope = state["scopes"][scope["parallel_scope_id"]]
            if target == pscope["join_node_id"] and tport == scope["branch_id"]:
                token["next_node_id"] = None
                self._complete_branch(defn, state, pscope, scope, token, status="completed",
                                      output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
                return
        token["status"] = "active"
        token["next_node_id"] = target
        if tport in ("body_return","break","continue"):
            token["pending_return"] = tport
        self.advance(defn, state, token["token_id"], hooks, run_ctx)

    # ------------------------------------------------------------------
    # parallel branch helpers
    # ------------------------------------------------------------------
    def _complete_branch(self, defn, state, pscope, bscope, token, *, status: str, output, error, hooks, run_ctx) -> None:
        bid = bscope["branch_id"]
        branch = pscope["branches"][bid]
        if branch["status"] in TERMINAL_BRANCH_STATUSES:
            token["next_node_id"] = None
            return
        branch["status"] = status
        branch["output"] = output if output is not None else None
        branch["error"] = error
        branch["last_node_id"] = token.get("last_node_id")
        token["next_node_id"] = None
        if status == "completed":
            token["status"] = "done"
        elif status == "failed":
            token["status"] = "failed"
            token["failure"] = error
        else:
            token["status"] = "done"
        hooks.event("BRANCH_COMPLETED", pscope["node_id"], {"parallel_id": pscope["node_id"], "branch_id": bid, "status": status, "error": error})

        if status == "failed" and pscope["failure_policy"] == "fail_fast":
            for obid, ob in pscope["branches"].items():
                if obid == bid:
                    continue
                if ob["status"] == "running":
                    ob["status"] = "cancelling"
                    self._cancel_branch_work(defn, state, pscope, obid, hooks, run_ctx)

        if all(b["status"] in TERMINAL_BRANCH_STATUSES for b in pscope["branches"].values()) and not pscope.get("join_enqueued"):
            pscope["join_enqueued"] = True
            # Reuse the token that was paused at the parallel node so that token
            # identity stays stable for enclosing loops and finalization.
            parent_tok = state["tokens"].get(pscope.get("parent_token_id"))
            if parent_tok is None:
                parent_tok = self._new_token(state, pscope["parent_path"][:], pscope["join_node_id"])
            else:
                parent_tok["status"] = "active"
                parent_tok["next_node_id"] = pscope["join_node_id"]
                parent_tok["scope_path"] = pscope["parent_path"][:]
            parent_tok["join_scope_id"] = pscope["scope_id"]
            self.advance(defn, state, parent_tok["token_id"], hooks, run_ctx)

    def _cancel_branch_work(self, defn, state, pscope, bid: str, hooks, run_ctx) -> None:
        branch = pscope["branches"][bid]
        bscope = state["scopes"].get(branch["branch_scope_id"])
        token = state["tokens"].get(branch["token_id"])
        if bscope is None or token is None:
            return
        pending = list(bscope.get("pending") or [])
        still_running = False
        for eid in pending:
            cancelled = False
            try:
                cancelled = bool(hooks.cancel_pending_execution(eid))
            except Exception:
                cancelled = False
            if cancelled:
                self._remove_pending(bscope, eid)
                info = state["executions"].get(eid)
                if info:
                    info["status"] = "cancelled"
                    set_node_result(bscope, info["node_id"], "cancelled",
                                    error={"code": PARALLEL_FAIL_FAST_CANCELLED,
                                           "message": "branch cancelled due to fail_fast failure in another branch",
                                           "details": [{"parallel_id": pscope["node_id"], "branch_id": bid}]})
            else:
                still_running = True
        # If the branch token is waiting on a job that was just cancelled (or it is in
        # a cancellable state), finish the branch now as cancelled.
        if token["status"] == "waiting_leaf":
            if token.get("waiting_execution_id") not in (bscope.get("pending") or []):
                token["status"] = "active"
                token["waiting_execution_id"] = None
                self._complete_branch(defn, state, pscope, bscope, token, status="cancelled",
                                      output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
        elif token["status"] == "waiting_subflow":
            # child run keeps running; branch completes as cancelled when child terminates
            return

    # ------------------------------------------------------------------
    # failure propagation & finalization
    # ------------------------------------------------------------------
    def _control_failure(self, defn, state, token, node, error: dict, hooks, run_ctx) -> None:
        scope = self._current_scope(state, token)
        self._record(defn, state, token, node, "failed", hooks, input={}, error=error, started=True, completed=True)
        set_node_result(scope, node["node_id"], "failed", error=error)
        token["last_node_id"] = node["node_id"]
        token["last_output"] = None
        self._propagate_failure(defn, state, token, error, hooks, run_ctx)

    def _propagate_failure(self, defn, state, token, error: dict, hooks, run_ctx) -> None:
        while True:
            scope = self._current_scope(state, token)
            if scope["type"] == "branch":
                pscope = state["scopes"][scope["parallel_scope_id"]]
                token["failure"] = error
                self._complete_branch(defn, state, pscope, scope, token, status="failed",
                                      output=token.get("last_output"), error=error, hooks=hooks, run_ctx=run_ctx)
                return
            if scope["type"] == "iteration":
                loop_scope = state["scopes"][scope["loop_scope_id"]]
                hooks.update_execution(loop_scope["execution_id"], status="failed", error=error, completed_at=hooks.now())
                parent_scope = state["scopes"][loop_scope["parent_path"][-1]]
                set_node_result(parent_scope, loop_scope["node_id"], "failed", error=error)
                token["scope_path"] = loop_scope["parent_path"][:]
                token["last_node_id"] = loop_scope["node_id"]
                continue
            if scope["type"] == "root":
                token["status"] = "failed"
                token["failure"] = error
                token["next_node_id"] = None
                state["terminal"] = {"status": "failed", "error": error, "output": None}
                return
            return

    def _maybe_finalize(self, state: dict, token: dict) -> None:
        if state.get("terminal") is not None:
            return
        for t in state["tokens"].values():
            if t["status"] not in TERMINAL_TOKEN_STATUSES:
                return
        latent = token.get("latent_failures") or []
        if latent:
            lf = latent[0]
            state["terminal"] = {
                "status": "failed",
                "error": {
                    "code": lf.get("code", PARALLEL_BRANCH_FAILED),
                    "message": lf.get("message", "parallel branch failed"),
                    "details": lf.get("details", []),
                },
                "output": None,
            }
        else:
            state["terminal"] = {"status": "success", "output": token.get("last_output"), "error": None}

    # ------------------------------------------------------------------
    # subflow completion (called when a child run reaches a terminal state)
    # ------------------------------------------------------------------
    def complete_subflow(self, defn: TaskDefinition, state: dict, scope_id: str, *,
                         child_status: str, child_output: Any, child_error: Optional[dict],
                         child_run_id: str, hooks, run_ctx: dict) -> bool:
        scope = state["scopes"].get(scope_id)
        if scope is None or scope.get("type") != "subflow" or scope.get("status") != "waiting":
            return False
        token = state["tokens"].get(scope.get("parent_token_id"))
        if token is None or token.get("waiting_scope_id") != scope_id:
            return False
        node_id = scope["node_id"]
        node = defn.nodes[node_id]
        eid = scope["execution_id"]
        policy = scope.get("failure_policy") or "fail_parent"
        parent_path = scope["parent_path"]
        token["waiting_scope_id"] = None
        token["waiting_execution_id"] = None
        token["current_execution_id"] = None
        token["scope_path"] = parent_path[:]
        parent_scope = state["scopes"][parent_path[-1]] if parent_path else state["scopes"]["root"]

        if state.get("cancel_requested") or state.get("terminal") is not None:
            hooks.update_execution(eid, status="cancelled",
                                   error={"code": "RUN_CANCELLED", "message": "parent run cancelled", "details": [], "child_run_id": child_run_id},
                                   completed_at=hooks.now())
            scope["status"] = "cancelled"
            token["status"] = "done"
            token["next_node_id"] = None
            return True

        if parent_scope["type"] == "branch":
            pscope = state["scopes"][parent_scope["parallel_scope_id"]]
            b = pscope["branches"][parent_scope["branch_id"]]
            if b["status"] == "cancelling":
                hooks.update_execution(eid, status="cancelled",
                                       error={"code": PARALLEL_FAIL_FAST_CANCELLED, "message": "branch cancelled", "details": [], "child_run_id": child_run_id},
                                       completed_at=hooks.now())
                set_node_result(parent_scope, node_id, "cancelled", error={"code": PARALLEL_FAIL_FAST_CANCELLED, "message": "branch cancelled", "details": [], "child_run_id": child_run_id})
                scope["status"] = "cancelled"
                token["status"] = "active"
                token["next_node_id"] = None
                self._complete_branch(defn, state, pscope, parent_scope, token, status="cancelled",
                                      output=token.get("last_output"), error=None, hooks=hooks, run_ctx=run_ctx)
                return True

        if child_status == "success":
            child_out = child_output if isinstance(child_output, dict) else {}
            mapping = (node.get("config") or {}).get("output_mapping")
            if mapping:
                out = {}
                for out_name, child_path in mapping.items():
                    out[out_name] = _dig(child_out, str(child_path))
            else:
                out = child_out
            hooks.update_execution(eid, status="success", output=out, completed_at=hooks.now())
            set_node_result(parent_scope, node_id, "success", output=out)
            scope["status"] = "completed"
            scope["output"] = out
            token["status"] = "active"
            token["last_subflow_node_id"] = node_id
            token["last_node_id"] = node_id
            token["last_output"] = out
            hooks.event("SUBFLOW_COMPLETED", node_id, {"child_run_id": child_run_id, "status": "success"})
            self._goto_successor(defn, state, token, node_id, "out", hooks, run_ctx)
            return True

        cerr = child_error if isinstance(child_error, dict) else {}
        default_code = "SUBFLOW_CANCELLED" if child_status == "cancelled" else "SUBFLOW_FAILED"
        error_obj = {
            "code": cerr.get("code") or default_code,
            "message": cerr.get("message") or f"child run ended with status {child_status}",
            "details": cerr.get("details") or [],
            "child_run_id": child_run_id,
        }
        hooks.update_execution(eid, status="failed", error=error_obj, output=None, completed_at=hooks.now())
        set_node_result(parent_scope, node_id, "failed", error=error_obj)
        scope["status"] = "failed"
        scope["error"] = error_obj
        token["last_subflow_node_id"] = node_id
        token["last_node_id"] = node_id
        token["last_output"] = None
        hooks.event("SUBFLOW_COMPLETED", node_id, {"child_run_id": child_run_id, "status": "failed", "error": error_obj})
        if policy == "handle_error":
            token["status"] = "active"
            token["next_node_id"] = defn.out_target(node_id, "error")
            self.advance(defn, state, token["token_id"], hooks, run_ctx)
        else:
            self._propagate_failure(defn, state, token, error_obj, hooks, run_ctx)
        return True


def _dig(data: Any, path: str, default: Any = None) -> Any:
    cur = data
    for seg in path.split("."):
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit() and int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            return default
    return cur
