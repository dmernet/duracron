"""Read-only definition analysis and editor completions."""
import json
import re
from collections import defaultdict

from sqlalchemy import text

from app.core.errors import EngineError, INVALID_REQUEST, NODE_NOT_FOUND
from app.functions.language import parts
from app.functions.registry import catalog
from app.introspection import task_version_diff, version_dependencies
from app.task_engine.parser import parse_definition
from app.task_engine.validator import validate_graph


def require(condition, message, field):
    if not condition:
        raise EngineError(INVALID_REQUEST, message, details=[{"field": field}])


def required_string(body, key):
    value = body.get(key)
    require(isinstance(value, str) and value.strip(), f"Expected nonempty {key}", key)
    return value


def definition(engine, body, *, validate=True):
    if "definition" in body:
        require("task_id" not in body and "version" not in body, "Use one definition source", "definition")
        raw = body["definition"]
    else:
        raw = engine.task_service.export_definition(required_string(body, "task_id"),
                                                    required_string(body, "version"))
    if validate:
        engine.task_service.validate(raw, "draft")
    return raw


def selected(task, body):
    nid = required_string(body, "node_id")
    if nid not in task.nodes:
        raise EngineError(NODE_NOT_FOUND, "Unknown node", details=[{"node_id": nid}])
    return nid


HINTS = {
    "REQUIRED_FIELD": "Complete the required fields.",
    "INVALID_TYPE": "Check the field type and whether a string was supplied by mistake.",
    "EXPRESSION_INVALID": "Check quotes, brackets and field paths.",
    "CONTEXT_REF_NOT_FOUND": "Check the path and supply upstream data for this branch or iteration.",
    "FUNCTION_NOT_FOUND": "Check the function name, version and provider status.",
    "METHOD_VERSION_NOT_FOUND": "Select a registered method version.",
    "UNKNOWN_FIELD": "Remove the unknown field or check its spelling.",
}


def validate(engine, body):
    raw = definition(engine, body, validate=False)
    mode = body.get("mode", "publish")
    require(mode in ("draft", "publish"), "Expected draft or publish", "mode")
    try:
        return engine.task_service.validate(raw, mode)
    except EngineError as exc:
        if exc.http_status >= 500:
            raise
        errors = exc.details if isinstance(exc.details, list) else []
        findings = []
        for item in errors or [{}]:
            detail = dict(item) if isinstance(item, dict) else {"message": str(item)}
            code = detail.setdefault("code", exc.code)
            detail.setdefault("message", exc.message)
            detail["hint"] = HINTS.get(code, "Check the node or field identified by this error.")
            findings.append(detail)
        return dict(valid=False, mode=mode, errors=findings)


def functions(engine, query):
    query = query.casefold().strip()
    with engine.db.read() as conn:
        rows = list(catalog(conn))
    items = [dict(row, preview_supported=row["provider_type"] == "builtin")
             for row in rows if query in str(row).casefold()]
    return dict(items=items, total=len(items))


def reachable(start, graph, skip=None):
    found = set()
    stack = [start]
    while stack:
        current = stack.pop()
        if current != skip and current not in found:
            found.add(current)
            stack.extend(graph.get(current, ()))
    return found


def expression_path(segments):
    return segments[0] + "".join(
        "." + key if isinstance(key, str) and re.fullmatch(r"[A-Za-z_]\w*", key, re.ASCII)
        else "[" + json.dumps(key, ensure_ascii=False) + "]" for key in segments[1:])


def _paths(tree):
    """Extract static paths from the engine's parsed expressions, including optional reads."""
    if isinstance(tree, tuple):
        cursor, keys = tree, []
        while cursor[0] == "get":
            keys.append(cursor[2])
            cursor = cursor[1]
        if cursor[0] == "root":
            yield expression_path([cursor[1], *reversed(keys)])
        else:
            for child in cursor[1:]:
                yield from _paths(child)
    elif isinstance(tree, (dict, list)):
        for child in tree.values() if isinstance(tree, dict) else tree:
            yield from _paths(child)


def references(value, dc1):
    if isinstance(value, dict):
        if isinstance(value.get("$ref"), str):
            yield value["$ref"]
        else:
            for child in value.values():
                yield from references(child, dc1)
    elif isinstance(value, list):
        for child in value:
            yield from references(child, dc1)
    elif dc1 and isinstance(value, str) and "${" in value:
        for tree in parts(value):
            yield from _paths(tree)


def schema_paths(path, schema, availability):
    yield dict(path=path, type=schema.get("type", "unknown"), availability=availability)
    for name, spec in schema.get("properties", {}).items():
        child = availability if name in schema.get("required", []) else "conditional"
        yield from schema_paths(expression_path([path, name]), spec, child)


def inspect_task(engine, body):
    task = parse_definition(definition(engine, body))
    nid = selected(task, body)
    problems = validate_graph(task)
    if problems:
        raise EngineError("TASK_VALIDATION_ERROR", "Cannot infer scope from invalid graph",
                          details=problems, http_status=422)
    forward, reverse = defaultdict(set), defaultdict(set)
    # Exclude iteration return edges. A body cannot supply direct outputs after its loop.
    for edge in task.edges:
        if not (task.node_type(edge["target"]) == "loop"
                and edge["target_port"] in ("break", "continue", "body_return")):
            forward[edge["source"]].add(edge["target"])
            reverse[edge["target"]].add(edge["source"])
    upstream = reachable(nid, reverse) - {nid}
    downstream = reachable(nid, forward) - {nid}
    visible = set(upstream)
    loops = []
    for owner in upstream:
        if task.node_type(owner) == "parallel":
            join = task.join_for_parallel(owner)
            if join in upstream or join == nid:
                visible -= reachable(owner, forward, skip=join) - {owner}
        elif task.node_type(owner) == "loop":
            if nid in reachable(task.out_target(owner, "body"), forward):
                loops.append(owner)
                visible.discard(owner)
    refs = list(schema_paths("input", task.input_schema, "always"))
    refs += [dict(path="run.id", type="string", availability="always"),
             dict(path="run.parent_id", type=["string", "null"], availability="always")]
    if loops:
        nearest = max(loops, key=lambda n: len(reachable(n, reverse)))
        fields = {"index": "integer", "state": "object", "nodes": "object"}
        if task.config(nearest).get("mode") == "for_each":
            fields["item"] = "unknown"
        refs.extend(dict(path="loop." + key, type=value, availability="always") for key, value in fields.items())
    schemas = {}
    for src in sorted(visible):
        cfg = task.config(src)
        schema = {}
        if task.node_type(src) == "condition.if":
            schema = {"type": "object", "required": ["result", "port"],
                      "properties": {"result": {"type": "boolean"}, "port": {"type": "string"}}}
        elif task.node_type(src) == "condition.case":
            schema = {"type": "object", "required": ["matched", "port"],
                      "properties": {"matched": {"type": "string"}, "port": {"type": "string"}}}
        elif task.node_type(src) == "loop":
            schema = {"type": "object", "required": ["count", "items", "iterations"],
                      "properties": {"count": {"type": "integer"}, "items": {"type": "array"},
                                     "iterations": {"type": "array"}}}
        elif task.node_type(src) == "method":
            key = (cfg["method_id"], cfg["method_version"])
            if key not in schemas:
                row = engine.registry.get_method_row(*key)
                schemas[key] = (row or {}).get("output_schema") or {}
            schema = schemas[key]
        optional = nid in reachable(task.entry_node_id, forward, skip=src)
        if task.node_type(src) == "subflow" and cfg.get("failure_policy") == "handle_error":
            optional = True
            refs.append(dict(path=expression_path(["nodes", src, "error"]), type="object", availability="conditional"))
        refs.extend(schema_paths(expression_path(["nodes", src, "output"]), schema,
                                 "conditional" if optional else "always"))
    dc1 = task.settings.get("expression_language") == "dc1"
    return dict(node_id=nid, upstream=sorted(upstream), downstream=sorted(downstream),
                used_references=sorted(set(references(task.config(nid), dc1))),
                references=refs, incoming=task.in_edges.get(nid, []), outgoing=task.out_targets_by_port(nid))


def impact(engine, task_id, version, against):
    deps = version_dependencies(engine.db, engine.registry, task_id, version)
    bindings = []
    for kind, listing in [("route", engine.route_service.list_routes),
                          ("schedule", engine.schedule_service.list_schedules)]:
        page = 1
        while True:
            data = listing(page=page, page_size=100, filters={"task_id": task_id})
            for row in data["items"]:
                bindings.append(dict(kind=kind, id=row[kind + "_id"], enabled=row["enabled"],
                                     task_version=row["task_version"], matches_target=row["task_version"] == version))
            if not data["items"] or page * 100 >= data["total"]:
                break
            page += 1
    # Pinned subflows are authored inside definitions, outside the method dependency index.
    with engine.db.read() as conn:
        rows = conn.execute(text(
            "SELECT task_id, version, status, definition_json FROM task_versions "
            "WHERE status IN ('published','draft') ORDER BY task_id,version"))
        for row in rows.mappings():
            for node in json.loads(row["definition_json"])["nodes"]:
                cfg = node["config"]
                if node["node_type"] == "subflow" and cfg["task_id"] == task_id:
                    bindings.append(dict(kind="subflow", id=row["task_id"], version=row["version"],
                                         node_id=node["node_id"], status=row["status"],
                                         task_version=cfg["task_version"], matches_target=cfg["task_version"] == version))
    diff = task_version_diff(engine.db, task_id, against, version) if against else None
    return dict(dependencies=deps, bindings=bindings, diff=diff, automatic_rebinding=False)
