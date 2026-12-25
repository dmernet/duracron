"""Read-only execution context view built from the persisted ExecutionState.

The context root exposes::

    input, run, nodes, loop, subflow, parallel

It is reconstructed from the Scope Stack on every evaluation; nodes never
mutate shared state directly (spec section 3 of doc #3 / section 5.6 of #4).
"""
from __future__ import annotations

from typing import Any, Optional


def _nodes_map(scope: dict) -> dict:
    view: dict[str, dict] = {}
    for nid, out in (scope.get("node_outputs") or {}).items():
        view.setdefault(nid, {})["output"] = out
    for nid, err in (scope.get("node_errors") or {}).items():
        view.setdefault(nid, {})["error"] = err
    return view


def build_context_root(state: dict, token: dict, run_ctx: dict) -> dict:
    """Build the read-only reference root for *token*'s current position."""
    nodes_view: dict[str, dict] = {}
    loop_view: Optional[dict] = None
    parallel_view: Optional[dict] = None

    for sid in token.get("scope_path", []):
        sc = state["scopes"].get(sid)
        if not sc:
            continue
        stype = sc.get("type")
        if stype in ("root", "iteration", "branch"):
            for nid, out in (sc.get("node_outputs") or {}).items():
                nodes_view.setdefault(nid, {})["output"] = out
            for nid, err in (sc.get("node_errors") or {}).items():
                nodes_view.setdefault(nid, {})["error"] = err
            if stype == "iteration":
                loop_view = {
                    "state": state["scopes"][sc["loop_scope_id"]].get("state",{}),
                    "item": sc.get("item"),
                    "index": sc.get("index"),
                    "nodes": _nodes_map(sc),
                }
        elif stype == "parallel":
            pv: dict[str, Any] = {}
            for bid, b in (sc.get("branches") or {}).items():
                bscope = state["scopes"].get(b.get("branch_scope_id"), {})
                entry: dict[str, Any] = {"nodes": _nodes_map(bscope)}
                if b.get("status") in ("completed", "failed", "cancelled", "skipped", "cancelling"):
                    if b.get("output") is not None:
                        entry["output"] = b.get("output")
                    if b.get("error") is not None:
                        entry["error"] = b.get("error")
                pv[bid] = entry
            parallel_view = pv

    root: dict[str, Any] = {
        "input": run_ctx.get("input") if isinstance(run_ctx.get("input"), dict) else {},
        "run": {"id": run_ctx.get("run_id"), "parent_id": run_ctx.get("parent_run_id")},
        "nodes": nodes_view,
    }
    if loop_view is not None:
        root["loop"] = loop_view
    if parallel_view is not None:
        root["parallel"] = parallel_view
    sf_node = token.get("last_subflow_node_id")
    if sf_node:
        sub: dict[str, Any] = {}
        nv = nodes_view.get(sf_node, {})
        if "output" in nv:
            sub["output"] = nv["output"]
        if "error" in nv:
            sub["error"] = nv["error"]
        root["subflow"] = sub
    if run_ctx.get("dc1"):
        from app.functions.language import Evaluation
        if loop_view is not None:
            for sid in reversed(token.get("scope_path",[])):
                if state["scopes"][sid]["type"]=="iteration":
                    if state["scopes"][state["scopes"][sid]["loop_scope_id"]].get("conditional"):
                        loop_view.pop("item",None)
                    break
        root["_dc1"]=Evaluation(run_ctx["dc1"],run_ctx["instant"],run_ctx.get("cancelled"))
    return root
