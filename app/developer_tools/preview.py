"""Pure previews: resolve authored data without materializing capabilities or invoking methods."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.core.errors import EngineError
from app.functions.builtin import NAMES
from app.functions.language import Evaluation, ROOTS, check_materialized
from app.functions.registry import calls
from app.task_engine.expressions import evaluate_case, evaluate_expression, resolve_value, validate_value_refs
from app.task_engine.parser import parse_definition
from app.task_engine.schema import validate_schema, validate_schema_structure
from app.run_ops import run_method_test
from .inspectors import HINTS, definition, references, require, selected


def context(body):
    data = body.get("context", {})
    require(isinstance(data, dict) and all(k in ROOTS and isinstance(v, dict) for k, v in data.items()),
            "Expected objects under input, run, nodes, loop, parallel or subflow", "context")
    return {"input": {}, "nodes": {}, **data}


def clock(settings, body):
    zone = body.get("timezone", settings.get("expression_timezone", "UTC"))
    try:
        ZoneInfo(zone)
    except (TypeError, ValueError, KeyError):
        raise EngineError("INVALID_REQUEST", "Invalid timezone", [{"field": "timezone"}]) from None
    if "instant" in body:
        try:
            when = datetime.fromisoformat(body["instant"])
            if when.tzinfo is None:
                raise ValueError
            when.astimezone(ZoneInfo(zone))
        except (TypeError, ValueError, OverflowError):
            raise EngineError("INVALID_REQUEST", "Use ISO time with offset", [{"field": "instant"}]) from None
    else:
        require(settings.get("expression_clock") != "scheduled", "Provide the scheduled instant", "instant")
        when = datetime.now(timezone.utc)
    return zone, when


def json_type(value):
    return {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object",
            list: "array", type(None): "null"}[type(value)]


def check_template(value, dc1):
    errors = validate_value_refs(value)
    if errors:
        raise EngineError("EXPRESSION_INVALID", errors[0][2], [{"field": e[0]} for e in errors], 422)
    if not dc1:
        return
    for name, _ in calls(value):
        if name not in NAMES:
            raise EngineError("FUNCTION_PREVIEW_UNSUPPORTED", "Use an explicit node test for plugin functions",
                              [{"function_id": name}], 422)


def preview_loop(cfg, root, limit):
    state = resolve_value(cfg.get("initial_state", {}), root)
    require(isinstance(state, dict) and cfg.get("update_state", {}).keys() <= state.keys(),
            "Invalid initial loop state", "config.initial_state")
    first = {"state": state, "index": 0, "nodes": {}}
    if cfg["mode"] == "for_each":
        rows = resolve_value(cfg["collection"], root)
        require(isinstance(rows, list), "Loop collection must be an array", "config.collection")
        maximum = min(cfg["max_iterations"], limit)
        if len(rows) > maximum:
            raise EngineError("LOOP_LIMIT_EXCEEDED", "Collection exceeds iteration limit",
                              [{"count": len(rows), "max_iterations": maximum}], 422)
        return dict(count=len(rows), enter=bool(rows), max_iterations=maximum,
                    items=rows[:20], truncated=len(rows) > 20, first={**first, "item": rows[0]} if rows else None)
    enter = cfg["mode"] != "while" or evaluate_expression(cfg["condition"], {**root, "loop": first})
    return dict(enter=enter, first=first if enter else None)


def preview_node(engine, task, nid, root):
    cfg, kind = task.config(nid), task.node_type(nid)
    check_template(cfg, "_dc1" in root)
    schema = None
    if kind == "condition.if":
        result = evaluate_expression(cfg["expression"], root)
        port = "true" if result else "false"
        value = dict(result=result, port=port, target=task.out_target(nid, port))
    elif kind == "condition.case":
        port = evaluate_case(cfg, root)
        value = dict(matched=port, port=port, target=task.out_target(nid, port))
    elif kind == "loop":
        value = preview_loop(cfg, root, engine.settings.max_loop_iterations)
    elif kind == "method":
        row = engine.registry.get_method_row(cfg["method_id"], cfg["method_version"])
        if row is None:
            raise EngineError("METHOD_VERSION_NOT_FOUND", "Unknown method version", http_status=404)
        schema = row["input_schema"]
        inputs = cfg.get("inputs", {})
        value = resolve_value(inputs, root)
        if "_dc1" in root:
            check_materialized(inputs, value)
    elif kind in ("end", "subflow"):
        key = "output_mapping" if kind == "end" else "input_mapping"
        require(key in cfg, "Provide an explicit mapping for preview", key)
        value = resolve_value(cfg[key], root)
        if kind == "end":
            schema = task.output_schema
    else:
        raise EngineError("NODE_PREVIEW_UNSUPPORTED", "Use a field template for this node type", http_status=422)
    return value, schema


def preview(engine, body):
    task = None
    if any(k in body for k in ("definition", "task_id", "version")):
        task = parse_definition(definition(engine, body))
    settings = task.settings if task else {"expression_language": "dc1"}
    zone, when = clock(settings, body)
    root = context(body)
    dc1 = settings.get("expression_language") == "dc1"
    if dc1:
        root["_dc1"] = Evaluation({"expression_timezone": zone}, when.timestamp())
    nid = selected(task, body) if task and "node_id" in body else None
    require(task or "node_id" not in body, "Node requires a definition", "node_id")
    require(not ("expression" in body and "template" in body), "Choose expression or template", "template")
    field = body.get("field", "config" if nid else "expression")
    require(isinstance(field, str), "Expected a field path", "field")
    schema = None
    try:
        if "expression" in body or "template" in body:
            template = body.get("template")
            if "expression" in body:
                expr = body["expression"]
                require(isinstance(expr, str) and 0 < len(expr.strip()) <= 8192, "Invalid expression", field)
                require(dc1, "Set settings.expression_language to dc1", "settings.expression_language")
                template = expr if "${" in expr else "${" + expr + "}"
            check_template(template, dc1)
            value = resolve_value(template, root)
            if dc1:
                check_materialized(template, value)
        else:
            require(nid, "Provide expression, template or node_id", "node_id")
            value, schema = preview_node(engine, task, nid, root)
            template = task.config(nid)
    except EngineError as exc:
        status = 422 if exc.code in {"CONTEXT_REF_NOT_FOUND", "EXPRESSION_TYPE_ERROR"} else exc.http_status
        details = exc.details if isinstance(exc.details, list) else [exc.details]
        raise EngineError(exc.code, exc.message, [*details, dict(node_id=nid, field=field,
                          hint=HINTS.get(exc.code, exc.message))], status) from exc
    if "schema" in body:
        schema = body["schema"]
        require(not validate_schema_structure(schema), "Invalid expected schema", "schema")
    errors = validate_schema(schema, value) if schema else []
    return dict(value=value, type=json_type(value), schema_errors=errors,
                matches_schema=not errors if schema is not None else None,
                used_references=sorted(set(references(template, dc1))),
                timezone=zone, instant=when.isoformat(), node_id=nid, field=field, executed=False)


def test_node(engine, body, actor, request_id):
    raw = definition(engine, body)
    task = parse_definition(raw)
    nid = selected(task, body)
    require(body.get("execute") is True, "Explicit execute=true required", "execute")
    allow = body.get("allow_side_effects", False)
    require(type(allow) is bool, "Expected boolean", "allow_side_effects")
    args = dict(context=context(body), allow_side_effects=allow)
    if "inputs" in body:
        args["inputs"] = body["inputs"]
    _, when = clock(task.settings, body)
    return run_method_test(engine, raw, nid, args, actor=actor, request_id=request_id,
                           unsaved="definition" in body, sample_instant=when.timestamp())
