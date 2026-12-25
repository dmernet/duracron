"""Task definition validation (Draft level and Publish level).

Draft validation: JSON structure, field types, node id uniqueness, node types,
basic config completeness, edge references, $ref / expression structure.

Publish validation: everything above plus constrained flow-graph analysis:
unique start, reachability, scoped termination (end / join / loop return),
port completeness, parallel join ownership, loop body return paths, controlled
cycles only, subflow references & cycle/depth checks, Method availability,
Response node / trigger_types consistency.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

from app.functions.language import predicate, validate_source
from app.http_modes import FIELDS, check_config
from app.core.errors import (
    EXPRESSION_INVALID,
    METHOD_DISABLED,
    METHOD_NOT_FOUND,
    METHOD_VERSION_NOT_FOUND,
    SUBFLOW_CYCLE_DETECTED,
    SUBFLOW_DEPTH_EXCEEDED,
    TASK_VERSION_NOT_FOUND,
    TASK_VERSION_NOT_PUBLISHED,
    EngineError,
    make_detail,
)
from app.task_engine.expressions import (
    BINARY_OPERATORS,
    validate_case_expression,
    validate_expression,
    validate_value_refs,
)
from app.task_engine.parser import (
    DEFAULT_TRIGGER_TYPES,
    HTTP_TRIGGER_TYPES,
    NODE_TYPES,
    VALID_TRIGGER_TYPES,
    TaskDefinition,
    parse_definition,
)
from app.task_engine.schema import validate_schema_structure

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
NODE_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")
METHOD_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,255}$")
BRANCH_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

TOP_LEVEL_KEYS = {
    "task_id", "name", "version", "description", "input_schema", "output_schema",
    "entry_node_id", "trigger_types", "nodes", "edges", "settings", "metadata",
}
NODE_KEYS = {"node_id", "node_type", "name", "config"}
EDGE_KEYS = {"source", "source_port", "target", "target_port"}
SETTINGS_KEYS = {"timeout", "max_execution_depth", "max_nodes_executed", "max_concurrent_runs"}

CONFIG_KEYS_BY_TYPE = {
    "start": set(),
    "end": {"output_mapping"},
    "method": {"method_id", "method_version", "inputs", "timeout", "retry"},
    "condition.if": {"expression"},
    "condition.case": {"expression", "cases", "default"},
    "loop": {"mode", "collection", "item_variable", "index_variable", "max_iterations"},
    "parallel": {"branches", "failure_policy"},
    "parallel.join": {"parallel_id", "wait_policy"},
    "subflow": {"task_id", "task_version", "input_mapping", "output_mapping", "failure_policy"},
    "response": FIELDS,
}
FORBIDDEN_METHOD_CONFIG_KEYS = {
    "plugin_id", "plugin", "plugin_version", "provider", "provider_id", "provider_version",
    "python_path", "module", "function", "handler", "file", "class", "entrypoint", "import",
}


def _d(node_id: Optional[str], field: Optional[str], code: str, message: str, **extra: Any) -> dict:
    return make_detail(node_id, field, code, message, **extra)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ===========================================================================
# Draft validation
# ===========================================================================
def validate_task_draft(raw: Any, stream_limits=None) -> list[dict]:
    errors: list[dict] = []
    if not isinstance(raw, dict):
        return [_d(None, "", "INVALID_TYPE", "Task definition must be a JSON object")]

    for key in sorted(set(raw.keys()) - TOP_LEVEL_KEYS):
        errors.append(_d(None, key, "UNKNOWN_FIELD", f"unknown top-level field '{key}'"))

    # task_id
    task_id = raw.get("task_id")
    if task_id is None:
        errors.append(_d(None, "task_id", "REQUIRED_FIELD", "task_id is required"))
    elif not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
        errors.append(_d(None, "task_id", "INVALID_FORMAT", "task_id must match [A-Za-z0-9_.-]{1,128}"))
    # name
    name = raw.get("name")
    if name is None:
        errors.append(_d(None, "name", "REQUIRED_FIELD", "name is required"))
    elif not isinstance(name, str) or not name.strip():
        errors.append(_d(None, "name", "INVALID_VALUE", "name must be a non-empty string"))
    # version
    version = raw.get("version")
    if version is None:
        errors.append(_d(None, "version", "REQUIRED_FIELD", "version is required"))
    elif not isinstance(version, str) or not SEMVER_RE.match(version):
        errors.append(_d(None, "version", "INVALID_FORMAT", "version must be a semantic version like 1.0.0"))
    # description
    if "description" in raw and raw["description"] is not None and not isinstance(raw["description"], str):
        errors.append(_d(None, "description", "INVALID_TYPE", "description must be a string"))
    # schemas
    for key in ("input_schema", "output_schema"):
        if key in raw and raw[key] is not None:
            if not isinstance(raw[key], dict):
                errors.append(_d(None, key, "INVALID_TYPE", f"{key} must be an object"))
            else:
                for msg in validate_schema_structure(raw[key], key):
                    errors.append(_d(None, key, "INVALID_SCHEMA", msg))
    # trigger_types
    if "trigger_types" in raw and raw["trigger_types"] is not None:
        tt = raw["trigger_types"]
        if not isinstance(tt, list) or not tt:
            errors.append(_d(None, "trigger_types", "INVALID_TYPE", "trigger_types must be a non-empty array"))
        else:
            seen_tt = set()
            for i, item in enumerate(tt):
                if not isinstance(item, str) or item not in VALID_TRIGGER_TYPES:
                    errors.append(_d(None, f"trigger_types[{i}]", "INVALID_VALUE", f"unsupported trigger type '{item}'"))
                elif item in seen_tt:
                    errors.append(_d(None, f"trigger_types[{i}]", "INVALID_VALUE", f"duplicate trigger type '{item}'"))
                else:
                    seen_tt.add(item)
    # entry_node_id
    entry = raw.get("entry_node_id")
    if entry is None:
        errors.append(_d(None, "entry_node_id", "REQUIRED_FIELD", "entry_node_id is required"))
    elif not isinstance(entry, str) or not entry:
        errors.append(_d(None, "entry_node_id", "INVALID_TYPE", "entry_node_id must be a non-empty string"))
    # settings
    settings = raw.get("settings")
    dc = isinstance(settings,dict) and settings.get("expression_language")=="dc1"
    if settings is not None:
        if not isinstance(settings, dict):
            errors.append(_d(None, "settings", "INVALID_TYPE", "settings must be an object"))
        else:
            if dc:
                from zoneinfo import ZoneInfo
                try:
                    ZoneInfo(settings.get("expression_timezone","UTC"))
                except (KeyError,ValueError,TypeError):
                    errors.append(_d(None,"settings.expression_timezone","INVALID_VALUE","Invalid timezone"))
                if settings.get("expression_clock","run_start") not in ("scheduled","run_start","node_start"):
                    errors.append(_d(None,"settings.expression_clock","INVALID_VALUE","Unknown clock"))
                if settings.get("expression_clock")=="scheduled" and raw.get("trigger_types")!=["schedule"]:
                    errors.append(_d(None,"settings.expression_clock","INVALID_VALUE","Requires schedule-only triggers"))
            for key in sorted(set(settings.keys()) - SETTINGS_KEYS - ({"expression_language","expression_timezone","expression_clock","function_versions"} if dc else set())):
                errors.append(_d(None, f"settings.{key}", "UNKNOWN_FIELD", f"unknown settings field '{key}'"))
            for key in SETTINGS_KEYS:
                if key in settings and (not _is_int(settings[key]) or settings[key] <= 0):
                    errors.append(_d(None, f"settings.{key}", "INVALID_VALUE", f"{key} must be a positive integer"))
            if "max_concurrent_runs" in settings:
                mcr = settings["max_concurrent_runs"]
                if isinstance(mcr, bool) or not _is_int(mcr) or mcr < 1 or mcr > 1000:
                    errors.append(_d(None, "settings.max_concurrent_runs", "INVALID_VALUE",
                                     "max_concurrent_runs must be an integer between 1 and 1000"))
    if "metadata" in raw and raw["metadata"] is not None and not isinstance(raw["metadata"], dict):
        errors.append(_d(None, "metadata", "INVALID_TYPE", "metadata must be an object"))

    # nodes
    nodes = raw.get("nodes")
    node_ids: set[str] = set()
    if nodes is None:
        errors.append(_d(None, "nodes", "REQUIRED_FIELD", "nodes is required"))
        nodes = []
    elif not isinstance(nodes, list) or not nodes:
        errors.append(_d(None, "nodes", "INVALID_VALUE", "nodes must be a non-empty array"))
        nodes = []

    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(_d(None, f"nodes[{i}]", "INVALID_TYPE", "node must be an object"))
            continue
        nid = node.get("node_id")
        nid_for_err = nid if isinstance(nid, str) else None
        if nid is None:
            errors.append(_d(None, f"nodes[{i}].node_id", "REQUIRED_FIELD", "node_id is required"))
        elif not isinstance(nid, str) or not NODE_ID_RE.match(nid):
            errors.append(_d(nid_for_err, "node_id", "INVALID_FORMAT", "node_id must match [A-Za-z_][A-Za-z0-9_-]{0,127}"))
        elif nid in node_ids:
            errors.append(_d(nid, "node_id", "DUPLICATE_NODE_ID", f"duplicate node_id '{nid}'"))
        else:
            node_ids.add(nid)
        for key in sorted(set(node.keys()) - NODE_KEYS):
            errors.append(_d(nid_for_err, f"nodes[{i}].{key}", "UNKNOWN_FIELD", f"unknown node field '{key}'"))
        ntype = node.get("node_type")
        if ntype is None:
            errors.append(_d(nid_for_err, "node_type", "REQUIRED_FIELD", "node_type is required"))
        elif not isinstance(ntype, str) or ntype not in NODE_TYPES:
            errors.append(_d(nid_for_err, "node_type", "UNKNOWN_NODE_TYPE", f"unsupported node_type '{ntype}'"))
        if "name" in node and node["name"] is not None and not isinstance(node["name"], str):
            errors.append(_d(nid_for_err, "name", "INVALID_TYPE", "node name must be a string"))
        config = node.get("config")
        if config is None:
            errors.append(_d(nid_for_err, "config", "REQUIRED_FIELD", "config is required (may be {})"))
            continue
        if not isinstance(config, dict):
            errors.append(_d(nid_for_err, "config", "INVALID_TYPE", "config must be an object"))
            continue
        if isinstance(ntype, str) and ntype in NODE_TYPES:
            if dc:
                for field,code,msg in validate_source(config):
                    errors.append(_d(nid_for_err,field,code,msg))
            _validate_node_config(nid_for_err, ntype, config, errors, dc, stream_limits)

    # edges
    edges = raw.get("edges")
    if edges is None:
        errors.append(_d(None, "edges", "REQUIRED_FIELD", "edges is required"))
        edges = []
    elif not isinstance(edges, list):
        errors.append(_d(None, "edges", "INVALID_TYPE", "edges must be an array"))
        edges = []
    seen_edges: set[tuple] = set()
    for i, edge in enumerate(edges):
        if not isinstance(edge, dict):
            errors.append(_d(None, f"edges[{i}]", "INVALID_TYPE", "edge must be an object"))
            continue
        for key in sorted(set(edge.keys()) - EDGE_KEYS):
            errors.append(_d(None, f"edges[{i}].{key}", "UNKNOWN_FIELD", f"unknown edge field '{key}'"))
        src = edge.get("source")
        tgt = edge.get("target")
        if not isinstance(src, str) or not src:
            errors.append(_d(None, f"edges[{i}].source", "REQUIRED_FIELD", "edge source is required"))
        elif src not in node_ids:
            errors.append(_d(None, f"edges[{i}].source", "UNKNOWN_NODE_REF", f"edge source '{src}' does not exist"))
        if not isinstance(tgt, str) or not tgt:
            errors.append(_d(None, f"edges[{i}].target", "REQUIRED_FIELD", "edge target is required"))
        elif tgt not in node_ids:
            errors.append(_d(src if isinstance(src, str) else None, f"edges[{i}].target", "UNKNOWN_NODE_REF", f"edge target '{tgt}' does not exist"))
        for pk in ("source_port", "target_port"):
            if pk in edge and edge[pk] is not None and (not isinstance(edge[pk], str) or not edge[pk].strip()):
                errors.append(_d(src if isinstance(src, str) else None, f"edges[{i}].{pk}", "INVALID_TYPE", f"{pk} must be a non-empty string"))
        if isinstance(src, str) and isinstance(tgt, str):
            sp = edge.get("source_port") if isinstance(edge.get("source_port"), str) and edge.get("source_port") else "out"
            tp = edge.get("target_port") if isinstance(edge.get("target_port"), str) and edge.get("target_port") else "in"
            key = (src, sp, tgt, tp)
            if key in seen_edges:
                errors.append(_d(src, f"edges[{i}]", "DUPLICATE_EDGE", f"duplicate edge {src}[{sp}] -> {tgt}[{tp}]"))
            seen_edges.add(key)

    return errors


def _validate_node_config(nid: Optional[str], ntype: str, cfg: dict, errors: list[dict], dc=False, stream_limits=None) -> None:
    allowed = CONFIG_KEYS_BY_TYPE[ntype]
    if dc and ntype=="loop":
        allowed=allowed|{"initial_state","update_state","condition","collect"}
    for key in sorted(set(cfg.keys()) - allowed):
        if ntype == "method" and key in FORBIDDEN_METHOD_CONFIG_KEYS:
            errors.append(_d(nid, f"config.{key}", "FORBIDDEN_FIELD",
                             f"Method node must not reference implementation details ('{key}'); only method_id + method_version are allowed"))
        else:
            errors.append(_d(nid, f"config.{key}", "UNKNOWN_FIELD", f"unknown config field '{key}' for node_type '{ntype}'"))

    if ntype == "start":
        return
    if ntype == "end":
        if "output_mapping" in cfg and not isinstance(cfg["output_mapping"], dict):
            errors.append(_d(nid, "config.output_mapping", "INVALID_TYPE", "output_mapping must be an object"))
        elif "output_mapping" in cfg:
            for field, code, msg in validate_value_refs(cfg["output_mapping"], "output_mapping"):
                errors.append(_d(nid, f"config.{field}", code, msg))
        return
    if ntype == "method":
        mid = cfg.get("method_id")
        if not isinstance(mid, str) or not METHOD_ID_RE.match(mid):
            errors.append(_d(nid, "config.method_id", "REQUIRED_FIELD" if mid is None else "INVALID_FORMAT",
                             "method_id is required and must be a valid method identifier"))
        mv = cfg.get("method_version")
        if not isinstance(mv, str) or not SEMVER_RE.match(mv):
            errors.append(_d(nid, "config.method_version", "REQUIRED_FIELD" if mv is None else "INVALID_FORMAT",
                             "method_version is required and must be a semantic version like 1.0.0"))
        if "inputs" in cfg and not isinstance(cfg["inputs"], dict):
            errors.append(_d(nid, "config.inputs", "INVALID_TYPE", "inputs must be an object"))
        elif "inputs" in cfg:
            for field, code, msg in validate_value_refs(cfg["inputs"], "inputs"):
                errors.append(_d(nid, f"config.{field}", code, msg))
        if "timeout" in cfg and (not _is_num(cfg["timeout"]) or cfg["timeout"] <= 0):
            errors.append(_d(nid, "config.timeout", "INVALID_VALUE", "timeout must be a positive number"))
        if "retry" in cfg:
            retry = cfg["retry"]
            if not isinstance(retry, dict):
                errors.append(_d(nid, "config.retry", "INVALID_TYPE", "retry must be an object"))
            else:
                for k in sorted(set(retry.keys()) - {"max_attempts", "delay_seconds", "backoff", "retry_on"}):
                    errors.append(_d(nid, f"config.retry.{k}", "UNKNOWN_FIELD", f"unknown retry field '{k}'"))
                if "max_attempts" in retry and (not _is_int(retry["max_attempts"]) or retry["max_attempts"] < 1):
                    errors.append(_d(nid, "config.retry.max_attempts", "INVALID_VALUE", "max_attempts must be an integer >= 1"))
                if "delay_seconds" in retry and (not _is_num(retry["delay_seconds"]) or retry["delay_seconds"] < 0):
                    errors.append(_d(nid, "config.retry.delay_seconds", "INVALID_VALUE", "delay_seconds must be a number >= 0"))
                if "backoff" in retry and retry["backoff"] not in {"fixed", "exponential"}:
                    errors.append(_d(nid, "config.retry.backoff", "INVALID_VALUE", "backoff must be 'fixed' or 'exponential'"))
                if "retry_on" in retry:
                    ro = retry["retry_on"]
                    if not isinstance(ro, list) or not ro:
                        errors.append(_d(nid, "config.retry.retry_on", "INVALID_VALUE", "retry_on must be a non-empty array"))
                    else:
                        for j, item in enumerate(ro):
                            if item not in {"execution_error", "timeout"}:
                                errors.append(_d(nid, f"config.retry.retry_on[{j}]", "INVALID_VALUE",
                                                 "retry_on supports only 'execution_error' and 'timeout' (business_error is never retried)"))
        return
    if ntype == "condition.if":
        if dc and isinstance(cfg.get("expression"),str) and predicate(cfg["expression"]):
            return
        if "expression" not in cfg:
            errors.append(_d(nid, "config.expression", "REQUIRED_FIELD", "condition.if requires an expression"))
        else:
            for field, code, msg in validate_expression(cfg["expression"], "expression"):
                errors.append(_d(nid, f"config.{field}", code, msg))
        return
    if ntype == "condition.case":
        if dc and "expression" not in cfg:
            cases=cfg.get("cases")
            ids={"default"}
            if not isinstance(cases,list) or not cases or cfg.get("default",True) is not True:
                errors.append(_d(nid,"config.cases","EXPRESSION_INVALID","Expected ordered cases"))
                return
            for case in cases:
                if not isinstance(case,dict) or set(case)!={"case_id","condition"} or not isinstance(case["case_id"],str) or not case["case_id"] or case["case_id"] in ids:
                    errors.append(_d(nid,"config.cases","EXPRESSION_INVALID","Invalid predicate case"))
                    continue
                ids.add(case["case_id"])
                cond=case["condition"]
                if not (isinstance(cond,str) and predicate(cond)) and validate_expression(cond):
                    errors.append(_d(nid,"config.cases","EXPRESSION_INVALID","Expected boolean expression"))
            return
        for field, code, msg in validate_case_expression(cfg):
            errors.append(_d(nid, f"config.{field}" if not field.startswith("config.") else field, code, msg))
        if "default" in cfg and not isinstance(cfg["default"], bool):
            errors.append(_d(nid, "config.default", "INVALID_TYPE", "default must be a boolean"))
        return
    if ntype == "loop":
        mode = cfg.get("mode")
        conditional=dc and mode in ("while","do_while")
        if dc:
            if type(cfg.get("collect",True)) is not bool or not isinstance(cfg.get("update_state",{}),dict):
                errors.append(_d(nid,"config","INVALID_VALUE","Invalid loop options"))
            if conditional:
                cond=cfg.get("condition")
                if "collection" in cfg or "item_variable" in cfg or not (isinstance(cond,str) and predicate(cond)) and validate_expression(cond):
                    errors.append(_d(nid,"config.condition","EXPRESSION_INVALID","Expected condition only"))
            elif "condition" in cfg:
                errors.append(_d(nid,"config.condition","INVALID_VALUE","for_each cannot have condition"))
        if not conditional and mode != "for_each":
            errors.append(_d(nid, "config.mode", "REQUIRED_FIELD" if mode is None else "UNSUPPORTED_VALUE",
                             "loop mode must be 'for_each'"))
        if conditional:
            pass
        elif "collection" not in cfg:
            errors.append(_d(nid, "config.collection", "REQUIRED_FIELD", "loop requires a collection"))
        else:
            for field, code, msg in validate_value_refs(cfg["collection"], "collection"):
                errors.append(_d(nid, f"config.{field}", code, msg))
        for var_key in ("item_variable", "index_variable"):
            if var_key in cfg and (not isinstance(cfg[var_key], str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", cfg[var_key])):
                errors.append(_d(nid, f"config.{var_key}", "INVALID_VALUE", f"{var_key} must be a valid identifier"))
        mi = cfg.get("max_iterations")
        if mi is None:
            errors.append(_d(nid, "config.max_iterations", "REQUIRED_FIELD", "max_iterations is required"))
        elif not _is_int(mi) or mi < 1:
            errors.append(_d(nid, "config.max_iterations", "INVALID_VALUE", "max_iterations must be an integer >= 1"))
        return
    if ntype == "parallel":
        branches = cfg.get("branches")
        if not isinstance(branches, list) or len(branches) < 2:
            errors.append(_d(nid, "config.branches", "REQUIRED_FIELD" if branches is None else "INVALID_VALUE",
                             "parallel requires at least two branches"))
        else:
            seen_b: set[str] = set()
            for i, b in enumerate(branches):
                base = f"config.branches[{i}]"
                if not isinstance(b, dict):
                    errors.append(_d(nid, base, "INVALID_TYPE", "branch must be an object"))
                    continue
                for k in sorted(set(b.keys()) - {"branch_id", "entry_node_id"}):
                    errors.append(_d(nid, f"{base}.{k}", "UNKNOWN_FIELD", f"unknown branch field '{k}'"))
                bid = b.get("branch_id")
                if not isinstance(bid, str) or not BRANCH_ID_RE.match(bid):
                    errors.append(_d(nid, f"{base}.branch_id", "INVALID_FORMAT", "branch_id must match [A-Za-z0-9_.-]{1,64}"))
                elif bid in seen_b:
                    errors.append(_d(nid, f"{base}.branch_id", "INVALID_VALUE", f"duplicate branch_id '{bid}'"))
                else:
                    seen_b.add(bid)
                if not isinstance(b.get("entry_node_id"), str) or not b.get("entry_node_id"):
                    errors.append(_d(nid, f"{base}.entry_node_id", "REQUIRED_FIELD", "branch requires entry_node_id"))
        if "failure_policy" in cfg and cfg["failure_policy"] not in {"continue", "fail_fast"}:
            errors.append(_d(nid, "config.failure_policy", "INVALID_VALUE", "failure_policy must be 'continue' or 'fail_fast'"))
        return
    if ntype == "parallel.join":
        if not isinstance(cfg.get("parallel_id"), str) or not cfg.get("parallel_id"):
            errors.append(_d(nid, "config.parallel_id", "REQUIRED_FIELD", "parallel.join requires parallel_id"))
        if "wait_policy" in cfg and cfg["wait_policy"] != "all":
            errors.append(_d(nid, "config.wait_policy", "UNSUPPORTED_VALUE", "DuraCron only supports wait_policy='all'"))
        return
    if ntype == "subflow":
        tid = cfg.get("task_id")
        if not isinstance(tid, str) or not TASK_ID_RE.match(tid):
            errors.append(_d(nid, "config.task_id", "REQUIRED_FIELD" if tid is None else "INVALID_FORMAT", "subflow requires a valid task_id"))
        tv = cfg.get("task_version")
        if not isinstance(tv, str) or not SEMVER_RE.match(tv):
            errors.append(_d(nid, "config.task_version", "REQUIRED_FIELD" if tv is None else "INVALID_FORMAT", "subflow requires task_version like 1.0.0"))
        for map_key in ("input_mapping", "output_mapping"):
            if map_key in cfg:
                if not isinstance(cfg[map_key], dict):
                    errors.append(_d(nid, f"config.{map_key}", "INVALID_TYPE", f"{map_key} must be an object"))
                elif map_key == "input_mapping":
                    for field, code, msg in validate_value_refs(cfg[map_key], "input_mapping"):
                        errors.append(_d(nid, f"config.{field}", code, msg))
                else:
                    for k, v in cfg[map_key].items():
                        if not isinstance(v, str) or not v:
                            errors.append(_d(nid, f"config.output_mapping.{k}", "INVALID_TYPE", "output_mapping values must be non-empty field paths"))
        if "failure_policy" in cfg and cfg["failure_policy"] not in {"fail_parent", "handle_error"}:
            errors.append(_d(nid, "config.failure_policy", "INVALID_VALUE", "failure_policy must be 'fail_parent' or 'handle_error'"))
        return
    if ntype == "response":
        try:
            check_config(cfg, stream_limits=stream_limits)
        except EngineError as exc:
            errors.append(_d(nid, "config", "RESPONSE_CONFIG_INVALID", exc.message))
        for key in ("filename", "location", "status_code"):
            if key in cfg:
                for field, code, msg in validate_value_refs(cfg[key], key):
                    errors.append(_d(nid, f"config.{field}", code, msg))
        if "status_code" in cfg and not isinstance(cfg["status_code"], dict) and (not _is_int(cfg["status_code"]) or not (100 <= cfg["status_code"] <= 599)):
            errors.append(_d(nid, "config.status_code", "INVALID_VALUE", "status_code must be an integer between 100 and 599"))
        if "headers" in cfg:
            if not isinstance(cfg["headers"], dict):
                errors.append(_d(nid, "config.headers", "INVALID_TYPE", "headers must be an object"))
            else:
                for field, code, msg in validate_value_refs(cfg["headers"], "headers"):
                    errors.append(_d(nid, f"config.{field}", code, msg))
        if "body" in cfg:
            for field, code, msg in validate_value_refs(cfg["body"], "body"):
                errors.append(_d(nid, f"config.{field}", code, msg))
        return


# ===========================================================================
# Publish-level graph analysis
# ===========================================================================
def allowed_source_ports(node: dict) -> set[str]:
    ntype = node["node_type"]
    cfg = node.get("config") or {}
    if ntype in {"start", "method", "response", "parallel.join"}:
        return {"out"}
    if ntype == "end":
        return set()
    if ntype == "subflow":
        return {"out", "error"} if cfg.get("failure_policy") == "handle_error" else {"out"}
    if ntype == "condition.if":
        return {"true", "false"}
    if ntype == "condition.case":
        ports = {c.get("case_id") for c in cfg.get("cases") or [] if isinstance(c, dict) and isinstance(c.get("case_id"), str)}
        ports.add("default")
        return ports
    if ntype == "loop":
        return {"body", "done"}
    if ntype == "parallel":
        return {b.get("branch_id") for b in cfg.get("branches") or [] if isinstance(b, dict) and isinstance(b.get("branch_id"), str)}
    return set()


def validate_graph(defn: TaskDefinition) -> list[dict]:
    """Constrained flow-graph analysis (assumes draft validation passed)."""
    errors: list[dict] = []
    nodes = defn.nodes
    adj: dict[str, list[dict]] = {}
    for e in defn.edges:
        adj.setdefault(e["source"], []).append(e)

    # --- entry / start node -------------------------------------------------
    starts = [nid for nid, n in nodes.items() if n["node_type"] == "start"]
    if len(starts) == 0:
        errors.append(_d(defn.entry_node_id, "entry_node_id", "ENTRY_NODE_INVALID", "Task must contain exactly one start node"))
    elif len(starts) > 1:
        for s in starts:
            errors.append(_d(s, "node_type", "MULTIPLE_START_NODES", "Task must contain exactly one start node"))
    if defn.entry_node_id not in nodes:
        errors.append(_d(None, "entry_node_id", "ENTRY_NODE_INVALID", f"entry_node_id '{defn.entry_node_id}' does not reference an existing node"))
    else:
        enode = nodes[defn.entry_node_id]
        if enode["node_type"] != "start":
            errors.append(_d(defn.entry_node_id, "entry_node_id", "ENTRY_NODE_INVALID", "entry_node_id must reference the start node"))
        elif len(starts) == 1 and starts[0] != defn.entry_node_id:
            errors.append(_d(defn.entry_node_id, "entry_node_id", "ENTRY_NODE_INVALID", "entry_node_id must reference the unique start node"))

    # --- parallel / join mapping -------------------------------------------
    join_for_parallel: dict[str, Optional[str]] = {}
    joins_by_parallel: dict[str, list[str]] = {}
    for nid, n in nodes.items():
        if n["node_type"] == "parallel.join":
            pid = (n.get("config") or {}).get("parallel_id")
            if pid not in nodes or nodes[pid]["node_type"] != "parallel":
                errors.append(_d(nid, "config.parallel_id", "INVALID_PARALLEL_REF",
                                 f"parallel.join '{nid}' references unknown parallel node '{pid}'"))
            else:
                joins_by_parallel.setdefault(pid, []).append(nid)
    for pid, js in joins_by_parallel.items():
        if len(js) > 1:
            for j in js:
                errors.append(_d(j, "config.parallel_id", "MULTIPLE_PARALLEL_JOINS",
                                 f"parallel node '{pid}' has multiple join nodes: {js}"))
        join_for_parallel[pid] = js[0]
    for nid, n in nodes.items():
        if n["node_type"] == "parallel" and nid not in join_for_parallel:
            errors.append(_d(nid, "config.branches", "PARALLEL_JOIN_MISSING",
                             f"parallel node '{nid}' has no matching parallel.join (config.parallel_id='{nid}')"))
            join_for_parallel[nid] = None

    # --- branch entry existence --------------------------------------------
    for nid, n in nodes.items():
        if n["node_type"] == "parallel":
            for i, b in enumerate((n.get("config") or {}).get("branches") or []):
                entry = b.get("entry_node_id")
                if entry not in nodes:
                    errors.append(_d(nid, f"config.branches[{i}].entry_node_id", "UNKNOWN_NODE_REF",
                                     f"branch entry_node_id '{entry}' does not exist"))

    returns={"body_return"}
    if defn.settings.get("expression_language")=="dc1":
        returns.update({"break","continue"})
    # --- port completeness & edge port legality -----------------------------
    for nid, n in nodes.items():
        allowed = allowed_source_ports(n)
        for port in sorted(allowed):
            if (nid, port) not in defn.out_edges:
                errors.append(_d(nid, "edges", "MISSING_OUTLET",
                                 f"node '{nid}' ({n['node_type']}) requires an outgoing edge on port '{port}'"))
    for i, e in enumerate(defn.edges):
        src = e["source"]
        tgt = e["target"]
        if src not in nodes or tgt not in nodes:
            continue
        snode = nodes[src]
        tnode = nodes[tgt]
        allowed_ports = allowed_source_ports(snode)
        sp = e["source_port"]
        if sp not in allowed_ports:
            errors.append(_d(src, f"edges[{i}].source_port", "INVALID_PORT",
                             f"port '{sp}' is not a valid outlet of node '{src}' ({snode['node_type']})"))
        # outgoing per-port uniqueness
        same_port = [x for x in adj.get(src, []) if x["source_port"] == sp]
        if len(same_port) > 1 and sp in allowed_ports:
            if same_port[0] is e:
                errors.append(_d(src, f"edges[{i}].source_port", "DUPLICATE_OUTLET",
                                 f"node '{src}' has multiple outgoing edges on port '{sp}'"))
        tp = e["target_port"]
        ttype = tnode["node_type"]
        if ttype == "start":
            errors.append(_d(src, f"edges[{i}].target", "INVALID_TARGET",
                             f"edges must not target the start node '{tgt}'"))
        elif ttype == "parallel.join":
            pid = (tnode.get("config") or {}).get("parallel_id")
            pnode = nodes.get(pid)
            valid_ports = {b.get("branch_id") for b in ((pnode or {}).get("config") or {}).get("branches") or []}
            if tp not in valid_ports:
                errors.append(_d(src, f"edges[{i}].target_port", "INVALID_TARGET_PORT",
                                 f"edge to parallel.join '{tgt}' must use target_port equal to one of its branch ids"))
        elif ttype == "loop":
            if tp not in returns | {"in"}:
                errors.append(_d(src, f"edges[{i}].target_port", "INVALID_TARGET_PORT",
                                 f"edge to loop node '{tgt}' supports only target_port 'in' or 'body_return'"))
        else:
            if tp != "in":
                errors.append(_d(src, f"edges[{i}].target_port", "INVALID_TARGET_PORT",
                                 f"node '{tgt}' ({ttype}) only accepts target_port 'in'"))

    # --- scoped DFS ---------------------------------------------------------
    color: dict[str, int] = {}
    owner: dict[str, str] = {}

    def dfs(nid: str, kind: str, scope: str, *, loop_node: Optional[str] = None,
            join: Optional[dict] = None, allow_join_entry: bool = False,
            from_node: Optional[str] = None) -> None:
        if nid not in nodes:
            return
        st = color.get(nid)
        if st == 2:
            if owner.get(nid) != scope:
                errors.append(_d(nid, "edges", "SCOPE_ESCAPE",
                                 f"node '{nid}' is reachable from multiple scopes ('{owner.get(nid)}' and '{scope}')"))
            return
        if st == 1:
            errors.append(_d(from_node or nid, "edges", "BACK_EDGE_NOT_ALLOWED",
                             f"uncontrolled cycle detected through node '{nid}'; loops must use a loop node"))
            return
        if nid in owner and owner[nid] != scope:
            errors.append(_d(nid, "edges", "SCOPE_ESCAPE",
                             f"node '{nid}' cannot be shared across scopes ('{owner[nid]}' and '{scope}')"))
            return
        owner[nid] = scope
        color[nid] = 1
        node = nodes[nid]
        ntype = node["node_type"]
        cfg = node.get("config") or {}

        if ntype == "end":
            if kind != "root":
                errors.append(_d(nid, "node_type", "END_IN_CONTROL_SCOPE",
                                 "end node is not allowed inside a loop body or parallel branch"))
            color[nid] = 2
            return

        if ntype == "parallel.join":
            if not allow_join_entry:
                errors.append(_d(nid, "edges", "CROSS_SCOPE_JOIN",
                                 f"parallel.join '{nid}' can only be reached from the branches of its parallel node"))
                color[nid] = 2
                return
            for e in adj.get(nid, []):
                dfs(e["target"], kind, scope, loop_node=loop_node, join=join, from_node=nid)
            color[nid] = 2
            return

        if ntype == "loop":
            body_target = defn.out_target(nid, "body")
            done_target = defn.out_target(nid, "done")
            if body_target and done_target:
                loop_scope = f"loop:{nid}"
                if body_target in nodes:
                    dfs(body_target, "loop", loop_scope, loop_node=nid)
                returned = any(
                    owner.get(e["source"]) == loop_scope and e["target"] == nid and e["target_port"] in returns
                    for e in defn.edges
                )
                if not returned:
                    errors.append(_d(nid, "edges", "LOOP_BODY_NO_RETURN",
                                     f"loop body of '{nid}' must return to the loop node via an edge with target_port='body_return'"))
                # The inner loop's done edge belongs to the enclosing scope.
                done_port = defn.out_edges[(nid, "done")]["target_port"]
                if done_port in returns:
                    if kind != "loop" or done_target != loop_node:
                        errors.append(_d(nid, "edges", "INVALID_BODY_RETURN",
                                         "Loop completion must return to its nearest owning loop"))
                else:
                    dfs(done_target, kind, scope, loop_node=loop_node, join=join, from_node=nid)
            color[nid] = 2
            return

        if ntype == "parallel":
            join_id = join_for_parallel.get(nid)
            for b in cfg.get("branches") or []:
                bid = b.get("branch_id")
                entry = b.get("entry_node_id")
                if entry not in nodes or join_id is None:
                    continue
                branch_scope = f"branch:{nid}:{bid}"
                dfs(entry, "branch", branch_scope, join={"node_id": join_id, "branch_id": bid})
                reached = any(
                    owner.get(e["source"]) == branch_scope and e["target"] == join_id
                    and e["target_port"] == bid
                    for e in defn.edges
                )
                if not reached:
                    errors.append(_d(nid, "edges", "BRANCH_NOT_JOINED",
                                     f"branch '{bid}' of parallel '{nid}' has no path to join '{join_id}'",
                                     branch_id=bid, join_node_id=join_id))
            if join_id is not None:
                dfs(join_id, kind, scope, loop_node=loop_node, join=join, allow_join_entry=True, from_node=nid)
            color[nid] = 2
            return

        # regular / condition / subflow / response nodes
        for e in adj.get(nid, []):
            tgt = e["target"]
            if tgt not in nodes:
                continue
            tport = e["target_port"]
            if kind == "loop" and tgt == loop_node and tport in returns:
                continue
            if kind == "branch" and join is not None and tgt == join["node_id"]:
                # valid branch termination (port legality validated above)
                continue
            tnode = nodes[tgt]
            ttype = tnode["node_type"]
            if ttype == "parallel.join":
                errors.append(_d(nid, "edges", "CROSS_SCOPE_JOIN",
                                 f"edge to parallel.join '{tgt}' is only allowed from its parallel branches"))
                continue
            if ttype == "loop" and tport in returns:
                errors.append(_d(nid, "edges", "INVALID_BODY_RETURN",
                                 f"body_return edge to loop '{tgt}' must originate inside its loop body"))
                continue
            dfs(tgt, kind, scope, loop_node=loop_node, join=join, from_node=nid)
        color[nid] = 2

    if defn.entry_node_id in nodes and nodes[defn.entry_node_id]["node_type"] == "start" and len(starts) == 1:
        dfs(defn.entry_node_id, "root", "root")
        for nid in nodes:
            if nid not in owner:
                errors.append(_d(nid, "nodes", "UNREACHABLE_NODE", f"node '{nid}' is not reachable from the start node"))

    for nid, node in nodes.items():
        if node["node_type"] != "response" or node["config"].get("body_mode") not in ("stream","sse"):
            continue
        cursor = defn.out_target(nid)
        seen = set()
        valid = owner.get(nid) == "root" and defn.trigger_types == ["webhook"]
        while cursor in nodes and cursor not in seen and nodes[cursor]["node_type"] == "method":
            seen.add(cursor)
            cfg = nodes[cursor]["config"]
            valid = valid and cfg["method_id"] not in ("core.delay","core.wait_for_signal") and not cfg.get("retry")
            valid = valid and sum(e["target"]==cursor for e in defn.edges)==1
            cursor = defn.out_target(cursor)
        if not valid or not seen or nodes.get(cursor,{}).get("node_type")!="end":
            errors.append(_d(nid,"config","RESPONSE_CONFIG_INVALID","Live output requires webhook-only linear Method suffix"))
    return errors


def validate_task_publish(
    raw: dict,
    *,
    resolve_method: Optional[Callable[[str, str], dict]] = None,
    get_task_version: Optional[Callable[[str, str], Optional[dict]]] = None,
    stream_limits=None,
    max_subflow_depth: int = 10,
) -> list[dict]:
    """Full publish-level validation. Returns list of error detail dicts."""
    errors = validate_task_draft(raw, stream_limits)
    if errors:
        return errors
    defn = parse_definition(raw)
    errors.extend(validate_graph(defn))

    # --- Method availability ------------------------------------------------
    if resolve_method is not None:
        for node in defn.method_nodes():
            cfg = node.get("config") or {}
            mid = cfg.get("method_id")
            mv = cfg.get("method_version")
            if not isinstance(mid, str) or not isinstance(mv, str):
                continue
            try:
                resolve_method(mid, mv)
            except EngineError as exc:
                errors.append(_d(node["node_id"], "config.method_id", exc.code, exc.message, method_id=mid, method_version=mv))

    # --- Response vs trigger_types -----------------------------------------
    triggers = set(defn.effective_trigger_types())
    if defn.response_nodes() and not (triggers & HTTP_TRIGGER_TYPES):
        for node in defn.response_nodes():
            errors.append(_d(node["node_id"], "node_type", "RESPONSE_NODE_REQUIRES_HTTP_TRIGGER",
                             "Response nodes require trigger_types to include 'webhook' or 'api'"))

    # --- Subflow references, cycle & depth ----------------------------------
    if get_task_version is not None:
        effective_max_depth = defn.max_execution_depth(max_subflow_depth)
        _check_subflows(defn, defn.task_id, {defn.task_id}, 0, effective_max_depth, get_task_version, errors, None)

    return errors


def _check_subflows(
    defn: TaskDefinition,
    root_task_id: str,
    chain: set[str],
    depth: int,
    max_depth: int,
    get_task_version: Callable[[str, str], Optional[dict]],
    errors: list[dict],
    parent_node_id: Optional[str],
) -> None:
    for node in defn.subflow_nodes():
        cfg = node.get("config") or {}
        tid = cfg.get("task_id")
        tv = cfg.get("task_version")
        if not isinstance(tid, str) or not isinstance(tv, str):
            continue
        if tid in chain or tid == root_task_id:
            errors.append(_d(node["node_id"], "config.task_id", SUBFLOW_CYCLE_DETECTED,
                             f"subflow call cycle detected: task '{tid}' is already in the call chain",
                             task_id=tid, task_version=tv))
            continue
        row = get_task_version(tid, tv)
        if row is None:
            errors.append(_d(node["node_id"], "config.task_version", TASK_VERSION_NOT_FOUND,
                             f"referenced task version {tid}@{tv} does not exist"))
            continue
        if row.get("status") != "published":
            errors.append(_d(node["node_id"], "config.task_version", TASK_VERSION_NOT_PUBLISHED,
                             f"referenced task version {tid}@{tv} is not published (status={row.get('status')})"))
            continue
        child_depth = depth + 1
        if child_depth > max_depth:
            errors.append(_d(node["node_id"], "config.task_id", SUBFLOW_DEPTH_EXCEEDED,
                             f"subflow nesting depth {child_depth} exceeds the allowed maximum {max_depth}",
                             max_depth=max_depth))
            continue
        try:
            import json
            child_defn = parse_definition(json.loads(row["definition_json"]))
        except Exception:
            continue
        _check_subflows(child_defn, root_task_id, chain | {tid}, child_depth, max_depth, get_task_version, errors, node["node_id"])
