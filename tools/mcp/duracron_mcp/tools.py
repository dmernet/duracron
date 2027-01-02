"""MCP tool catalog for DuraCron.

Eighteen tools cover discovery, task authoring, triggers and diagnostics and
map directly onto documented ``/api/v1`` operations. Every tool declares the
scopes it needs; permission profiles decide which scopes a caller holds.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .client import ApiError, EngineClient

# --------------------------------------------------------------------------
# Permission profiles
# --------------------------------------------------------------------------
# Scopes are coarse capabilities rather than per-tool switches so new tools
# slot into an existing profile without rewriting policy.
#   read    - inspect capabilities, catalogs, tasks, runs
#   author  - create/edit drafts, validate definitions, prepare disabled triggers
#   operate - publish versions, run tasks, activate triggers
PROFILES: dict[str, frozenset[str]] = {
    "read_only": frozenset({"read"}),
    "workflow_author": frozenset({"read", "author"}),
    "operator": frozenset({"read", "author", "operate"}),
    "plugin_developer": frozenset({"read", "author"}),
    "administrator": frozenset({"read", "author", "operate"}),
}
DEFAULT_PROFILE = "operator"
PROFILE_DESCRIPTIONS = {
    "read_only": "Discover capabilities and inspect authorized run data.",
    "workflow_author": "Create and edit drafts, validate definitions and prepare disabled triggers.",
    "operator": "Publish, run and activate approved workflows.",
    "plugin_developer": "Authoring profile reserved for plugin development tools.",
    "administrator": "Full access to every tool in this server.",
}


class InputError(Exception):
    """Bad tool arguments (reported as INVALID_INPUT without hitting the engine)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    scopes: frozenset[str]
    input_schema: dict
    handler: Callable[[EngineClient, dict], Any]
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    open_world: bool = False

    def annotations(self) -> dict:
        return {
            "title": self.title,
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }

    def descriptor(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations(),
        }


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _require(args: dict, *names: str) -> tuple[Any, ...]:
    missing = [n for n in names if args.get(n) in (None, "")]
    if missing:
        raise InputError("Missing required argument(s): " + ", ".join(missing))
    return tuple(args[n] for n in names)


def _page(args: dict) -> dict:
    query: dict[str, Any] = {}
    for key in ("page", "page_size"):
        if args.get(key) is not None:
            query[key] = args[key]
    return query


def _paginated(args: dict, extra: tuple[str, ...] = ()) -> dict:
    query = _page(args)
    for key in extra:
        if args.get(key) not in (None, ""):
            query[key] = args[key]
    return query


def _q(value: Any) -> str:
    from urllib.parse import quote

    return quote(str(value), safe="")


def _method_summary(item: dict) -> dict:
    keys = ("method_id", "version", "name", "description", "provider_type", "provider_id",
            "status", "side_effect", "idempotency")
    return {k: item.get(k) for k in keys if item.get(k) is not None}


def _function_summary(item: dict) -> dict:
    keys = ("function_id", "version", "signature", "provider_type", "provider_id",
            "status", "descriptor_complete")
    return {k: item.get(k) for k in keys if item.get(k) is not None}


def _plugin_summary(item: dict) -> dict:
    keys = ("plugin_id", "version", "name", "status", "description")
    return {k: item.get(k) for k in keys if item.get(k) is not None}


def _strip_secret_values(data: Any) -> Any:
    """Secrets are write-only; never echo a value field even if a proxy adds one."""
    if isinstance(data, dict):
        out = {}
        for key, item in data.items():
            if str(key).lower() in ("value", "secret", "secret_value"):
                continue
            out[key] = _strip_secret_values(item)
        return out
    if isinstance(data, list):
        return [_strip_secret_values(item) for item in data]
    return data


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
def _get_capabilities(client: EngineClient, args: dict) -> Any:
    sections = args.get("sections") or ["meta", "methods", "functions", "plugins"]
    if not isinstance(sections, list):
        raise InputError("sections must be an array of section names")
    allowed = {"meta", "methods", "functions", "plugins", "plugins_summary"}
    unknown = [s for s in sections if s not in allowed]
    if unknown:
        raise InputError("Unknown section(s): " + ", ".join(map(str, unknown)))

    out: dict[str, Any] = {}
    if "meta" in sections:
        out["identity"] = client.request("GET", "/api/v1")
        out["meta"] = client.request("GET", "/api/v1/meta")
    if "methods" in sections:
        data = client.request("GET", "/api/v1/methods", query={"page_size": 200})
        items = data.get("items", []) if isinstance(data, dict) else []
        out["methods"] = {
            "total": data.get("total", len(items)) if isinstance(data, dict) else len(items),
            "items": [_method_summary(i) for i in items],
            "note": "Truncated summary; call list_methods or get_method for complete schemas.",
        }
    if "functions" in sections:
        data = client.request("GET", "/api/v1/functions", query={"page_size": 200})
        items = data.get("items", []) if isinstance(data, dict) else []
        out["functions"] = {
            "total": data.get("total", len(items)) if isinstance(data, dict) else len(items),
            "items": [_function_summary(i) for i in items],
        }
    if "plugins" in sections or "plugins_summary" in sections:
        data = client.request("GET", "/api/v1/plugins", query={"page_size": 200})
        items = data.get("items", []) if isinstance(data, dict) else []
        out["plugins"] = {
            "total": data.get("total", len(items)) if isinstance(data, dict) else len(items),
            "items": [_plugin_summary(i) for i in items],
        }
    return out


def _list_methods(client: EngineClient, args: dict) -> Any:
    query = _paginated(args, ("method_id", "plugin_id", "provider_type", "status", "version"))
    return client.request("GET", "/api/v1/methods", query=query)


def _get_method(client: EngineClient, args: dict) -> Any:
    method_id = _require(args, "method_id")[0]
    version = args.get("version")
    if version:
        return client.request("GET", f"/api/v1/methods/{_q(method_id)}/versions/{_q(version)}")
    return client.request("GET", f"/api/v1/methods/{_q(method_id)}")


def _list_functions(client: EngineClient, args: dict) -> Any:
    return client.request("GET", "/api/v1/functions", query=_page(args))


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
def _list_tasks(client: EngineClient, args: dict) -> Any:
    return client.request("GET", "/api/v1/tasks", query=_page(args))


def _get_task(client: EngineClient, args: dict) -> Any:
    task_id = _require(args, "task_id")[0]
    version = args.get("version")
    if version:
        return client.request("GET", f"/api/v1/tasks/{_q(task_id)}/versions/{_q(version)}")
    return client.request("GET", f"/api/v1/tasks/{_q(task_id)}")


def _validate_task(client: EngineClient, args: dict) -> Any:
    definition = args.get("definition")
    if not isinstance(definition, dict):
        raise InputError("definition must be a task definition object")
    mode = args.get("mode") or "draft"
    if mode not in ("draft", "publish"):
        raise InputError("mode must be 'draft' or 'publish'")
    return client.request("POST", "/api/v1/tasks/validate", query={"mode": mode}, body=definition)


def _create_task(client: EngineClient, args: dict) -> Any:
    definition = args.get("definition")
    if not isinstance(definition, dict):
        raise InputError("definition must be a task definition object")
    return client.request("POST", "/api/v1/tasks", body=definition)


def _update_task(client: EngineClient, args: dict) -> Any:
    task_id, version = _require(args, "task_id", "version")
    definition = args.get("definition")
    if not isinstance(definition, dict):
        raise InputError("definition must be a task definition object")
    headers = {}
    if args.get("if_match") not in (None, ""):
        headers["If-Match"] = _if_match(args["if_match"])
    return client.request(
        "PUT", f"/api/v1/tasks/{_q(task_id)}/versions/{_q(version)}",
        body=definition, headers=headers,
    )


def _publish_task(client: EngineClient, args: dict) -> Any:
    task_id, version = _require(args, "task_id", "version")
    headers = {}
    if args.get("if_match") not in (None, ""):
        headers["If-Match"] = _if_match(args["if_match"])
    return client.request(
        "POST", f"/api/v1/tasks/{_q(task_id)}/versions/{_q(version)}/publish",
        body={}, headers=headers,
    )


def _run_task(client: EngineClient, args: dict) -> Any:
    task_id, version = _require(args, "task_id", "version")
    mode = args.get("mode") or "published"
    if mode not in ("published", "draft"):
        raise InputError("mode must be 'published' or 'draft'")
    body: dict[str, Any] = {}
    if args.get("input") is not None:
        if not isinstance(args["input"], dict):
            raise InputError("input must be a JSON object")
        body["input"] = args["input"]
    headers = {}
    if args.get("idempotency_key"):
        headers["Idempotency-Key"] = str(args["idempotency_key"])
    return client.request(
        "POST", f"/api/v1/tasks/{_q(task_id)}/versions/{_q(version)}/run",
        query={"mode": mode}, body=body, headers=headers,
    )


def _if_match(value: Any) -> str:
    """Engine examples show quoted ETags ("1"); accept both '1' and 1."""
    text = str(value).strip()
    if text.startswith('"') and text.endswith('"'):
        return text
    return f'"{text}"'


# --------------------------------------------------------------------------
# Triggers
# --------------------------------------------------------------------------
def _list_routes(client: EngineClient, args: dict) -> Any:
    return client.request("GET", "/api/v1/routes", query=_paginated(args, ("task_id", "enabled")))


def _create_route(client: EngineClient, args: dict, scopes: frozenset[str] | None = None) -> Any:
    name, path, http_method, task_id, task_version = _require(
        args, "name", "path", "http_method", "task_id", "task_version")
    enabled = args.get("enabled", False)
    if enabled and scopes is not None and "operate" not in scopes:
        raise ApiError(
            "PERMISSION_DENIED",
            "This profile can only create disabled routes. Ask an operator to enable it.",
            hint="Omit enabled (or pass enabled=false) to prepare a disabled route.",
        )
    body = {
        "name": name,
        "path": path,
        "http_method": http_method,
        "task_id": task_id,
        "task_version": task_version,
        "enabled": bool(enabled),
    }
    if args.get("config") is not None:
        body["config"] = args["config"]
    return client.request("POST", "/api/v1/routes", body=body)


def _list_schedules(client: EngineClient, args: dict) -> Any:
    return client.request("GET", "/api/v1/schedules", query=_paginated(args, ("task_id", "enabled")))


def _create_schedule(client: EngineClient, args: dict, scopes: frozenset[str] | None = None) -> Any:
    name, cron_expression, task_id, task_version = _require(
        args, "name", "cron_expression", "task_id", "task_version")
    enabled = args.get("enabled", False)
    if enabled and scopes is not None and "operate" not in scopes:
        raise ApiError(
            "PERMISSION_DENIED",
            "This profile can only create disabled schedules. Ask an operator to enable it.",
            hint="Omit enabled (or pass enabled=false) to prepare a disabled schedule.",
        )
    body: dict[str, Any] = {
        "name": name,
        "cron_expression": cron_expression,
        "task_id": task_id,
        "task_version": task_version,
        "enabled": bool(enabled),
        "timezone": args.get("timezone") or "UTC",
    }
    for key in ("input", "misfire_policy", "overlap_policy"):
        if args.get(key) is not None:
            body[key] = args[key]
    return client.request("POST", "/api/v1/schedules", body=body)


# --------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------
def _list_runs(client: EngineClient, args: dict) -> Any:
    query = _paginated(args, ("status", "task_id", "task_version", "parent_run_id",
                              "trigger_source", "run_id", "run_kind"))
    return client.request("GET", "/api/v1/runs", query=query)


def _get_run(client: EngineClient, args: dict) -> Any:
    run_id = _require(args, "run_id")[0]
    return client.request("GET", f"/api/v1/runs/{_q(run_id)}")


def _get_run_nodes(client: EngineClient, args: dict) -> Any:
    run_id = _require(args, "run_id")[0]
    return client.request("GET", f"/api/v1/runs/{_q(run_id)}/nodes", query=_page(args))


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
PAGE_PROPS = {
    "page": {"type": "integer", "minimum": 1, "description": "Page number (default 1)."},
    "page_size": {"type": "integer", "minimum": 1, "maximum": 500,
                  "description": "Items per page (default 20, max 500)."},
}

TASK_DEFINITION_SCHEMA = {
    "type": "object",
    "description": "Task definition: task_id, name, version, entry_node_id, nodes, edges, "
                   "optional trigger_types/input_schema/output_schema/settings/metadata.",
    "properties": {
        "task_id": {"type": "string"},
        "name": {"type": "string"},
        "version": {"type": "string", "description": "Semantic version, e.g. 1.0.0"},
        "description": {"type": "string"},
        "entry_node_id": {"type": "string"},
        "trigger_types": {"type": "array", "items": {"type": "string",
                          "enum": ["api", "schedule", "subflow", "webhook"]}},
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "settings": {"type": "object"},
        "metadata": {"type": "object"},
        "nodes": {"type": "array", "items": {"type": "object"}},
        "edges": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["task_id", "name", "version", "entry_node_id", "nodes", "edges"],
}


def _schema(props: dict | None = None, required: list[str] | None = None) -> dict:
    out: dict[str, Any] = {"type": "object", "properties": props or {},
                           "additionalProperties": False}
    if required:
        out["required"] = required
    return out


def _build_tools() -> dict[str, Tool]:
    tools: list[Tool] = [
        Tool(
            name="get_capabilities",
            title="Get capabilities",
            description="Read instance identity, feature flags, node/trigger types, discovery links "
                        "and summarized catalogs of installed methods, functions and plugins. "
                        "Call this first before authoring or diagnosing.",
            scopes=frozenset({"read"}),
            input_schema=_schema({
                "sections": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["meta", "methods", "functions", "plugins"]},
                    "description": "Subset of catalogs to include (default: all).",
                },
            }),
            handler=_get_capabilities,
        ),
        Tool(
            name="list_methods",
            title="List methods",
            description="List registered method versions with provider, status, side effects and "
                        "idempotency. Filter by method_id, plugin_id, provider_type, status or version.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS, **{
                "method_id": {"type": "string"},
                "plugin_id": {"type": "string"},
                "provider_type": {"type": "string"},
                "status": {"type": "string"},
                "version": {"type": "string"},
            }}),
            handler=_list_methods,
        ),
        Tool(
            name="get_method",
            title="Get method",
            description="Fetch the full descriptor of a method (or one exact version): input/output "
                        "schemas, timeout, retry policy, idempotency and side-effect flag. "
                        "Resolve exact versions before putting a method into a task node.",
            scopes=frozenset({"read"}),
            input_schema=_schema({
                "method_id": {"type": "string"},
                "version": {"type": "string", "description": "Optional exact version."},
            }, ["method_id"]),
            handler=_get_method,
        ),
        Tool(
            name="list_functions",
            title="List functions",
            description="List pure expression functions (signatures, parameters, return schema, "
                        "descriptor completeness) for use in dc1 expressions.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS}),
            handler=_list_functions,
        ),
        Tool(
            name="list_tasks",
            title="List tasks",
            description="List task definitions with versions, status and timestamps (paginated).",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS}),
            handler=_list_tasks,
        ),
        Tool(
            name="get_task",
            title="Get task",
            description="Get a task summary with its version list, or one exact version definition "
                        "when version is provided.",
            scopes=frozenset({"read"}),
            input_schema=_schema({
                "task_id": {"type": "string"},
                "version": {"type": "string", "description": "Optional exact version."},
            }, ["task_id"]),
            handler=_get_task,
        ),
        Tool(
            name="validate_task",
            title="Validate task",
            description="Validate a task definition before persisting it. mode='draft' checks the "
                        "definition; mode='publish' checks publication invariants (graph legality, "
                        "bindings, dependencies). No state is written.",
            scopes=frozenset({"read"}),
            input_schema=_schema({
                "definition": TASK_DEFINITION_SCHEMA,
                "mode": {"type": "string", "enum": ["draft", "publish"], "default": "draft"},
            }, ["definition"]),
            handler=_validate_task,
        ),
        Tool(
            name="create_task",
            title="Create task draft",
            description="Create a task definition as a draft version. Validate first. "
                        "Creating a draft does not publish it.",
            scopes=frozenset({"author"}),
            input_schema=_schema({"definition": TASK_DEFINITION_SCHEMA}, ["definition"]),
            handler=_create_task,
            read_only=False,
        ),
        Tool(
            name="update_task",
            title="Update task draft",
            description="Replace an existing draft version. Only draft versions are mutable; "
                        "published versions are immutable. Pass if_match with the revision read "
                        "from get_task to guard against stale updates.",
            scopes=frozenset({"author"}),
            input_schema=_schema({
                "task_id": {"type": "string"},
                "version": {"type": "string"},
                "definition": TASK_DEFINITION_SCHEMA,
                "if_match": {"type": ["string", "integer"],
                             "description": "Revision or ETag from the current draft."},
            }, ["task_id", "version", "definition"]),
            handler=_update_task,
            read_only=False,
            idempotent=False,
        ),
        Tool(
            name="publish_task",
            title="Publish task version",
            description="Publish a validated task version. Requires the operator profile. "
                        "Publication is an activation step: confirm with the operator before calling.",
            scopes=frozenset({"operate"}),
            input_schema=_schema({
                "task_id": {"type": "string"},
                "version": {"type": "string"},
                "if_match": {"type": ["string", "integer"]},
            }, ["task_id", "version"]),
            handler=_publish_task,
            read_only=False,
            idempotent=False,
        ),
        Tool(
            name="run_task",
            title="Run task",
            description="Start a run of a published task version (or a draft with mode='draft'). "
                        "Requires the operator profile. Pass idempotency_key to avoid duplicate runs "
                        "when retrying. A returned run_id may still be executing; inspect with get_run.",
            scopes=frozenset({"operate"}),
            input_schema=_schema({
                "task_id": {"type": "string"},
                "version": {"type": "string"},
                "input": {"type": "object", "description": "Task input object."},
                "mode": {"type": "string", "enum": ["published", "draft"], "default": "published"},
                "idempotency_key": {"type": "string", "maxLength": 255},
            }, ["task_id", "version"]),
            handler=_run_task,
            read_only=False,
            idempotent=False,
            open_world=True,
        ),
        Tool(
            name="list_routes",
            title="List routes",
            description="List webhook routes with the bound task version and enabled state.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS, **{
                "task_id": {"type": "string"},
                "enabled": {"type": "string", "description": "true or false"},
            }}),
            handler=_list_routes,
        ),
        Tool(
            name="create_route",
            title="Create route",
            description="Create a webhook route bound to a published task version with webhook "
                        "enabled. Routes are created DISABLED unless enabled=true is passed, which "
                        "requires the operator profile. Path is relative to /webhooks/.",
            scopes=frozenset({"author"}),
            input_schema=_schema({
                "name": {"type": "string"},
                "path": {"type": "string", "description": "Path relative to /webhooks/."},
                "http_method": {"type": "string",
                                "enum": ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"]},
                "task_id": {"type": "string"},
                "task_version": {"type": "string"},
                "enabled": {"type": "boolean", "default": False},
                "config": {"type": "object"},
            }, ["name", "path", "http_method", "task_id", "task_version"]),
            handler=_create_route,
            read_only=False,
            idempotent=False,
        ),
        Tool(
            name="list_schedules",
            title="List schedules",
            description="List cron schedules with bound task version, cron expression, timezone and "
                        "enabled state.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS, **{
                "task_id": {"type": "string"},
                "enabled": {"type": "string", "description": "true or false"},
            }}),
            handler=_list_schedules,
        ),
        Tool(
            name="create_schedule",
            title="Create schedule",
            description="Create a cron schedule bound to a published task version with schedule "
                        "enabled. Provide a five-field cron expression and explicit IANA timezone. "
                        "Schedules are created DISABLED unless enabled=true is passed, which "
                        "requires the operator profile.",
            scopes=frozenset({"author"}),
            input_schema=_schema({
                "name": {"type": "string"},
                "cron_expression": {"type": "string", "description": "Five-field cron expression."},
                "task_id": {"type": "string"},
                "task_version": {"type": "string"},
                "timezone": {"type": "string", "default": "UTC", "description": "IANA time zone."},
                "input": {"type": "object", "description": "Default input for scheduled runs."},
                "misfire_policy": {"type": "string", "enum": ["run_once", "skip"]},
                "overlap_policy": {"type": "string", "enum": ["allow", "skip"]},
                "enabled": {"type": "boolean", "default": False},
            }, ["name", "cron_expression", "task_id", "task_version"]),
            handler=_create_schedule,
            read_only=False,
            idempotent=False,
        ),
        Tool(
            name="list_runs",
            title="List runs",
            description="List runs with status, trigger, task version and timing. Filter by status, "
                        "task_id, task_version, run_id, parent_run_id, trigger_source or run_kind.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS, **{
                "status": {"type": "string"},
                "task_id": {"type": "string"},
                "task_version": {"type": "string"},
                "parent_run_id": {"type": "string"},
                "trigger_source": {"type": "string"},
                "run_id": {"type": "string"},
                "run_kind": {"type": "string"},
            }}),
            handler=_list_runs,
        ),
        Tool(
            name="get_run",
            title="Get run",
            description="Get a run record: status, input/output/error, trigger metadata, timestamps "
                        "and timings. Use get_run_nodes for step-level details.",
            scopes=frozenset({"read"}),
            input_schema=_schema({"run_id": {"type": "string"}}, ["run_id"]),
            handler=_get_run,
        ),
        Tool(
            name="get_run_nodes",
            title="Get run nodes",
            description="List node executions for a run with status, attempts, inputs/outputs and "
                        "errors. This is the place to find the first failed step.",
            scopes=frozenset({"read"}),
            input_schema=_schema({**PAGE_PROPS, "run_id": {"type": "string"}}, ["run_id"]),
            handler=_get_run_nodes,
        ),
    ]
    return {t.name: t for t in tools}


TOOLS: dict[str, Tool] = _build_tools()


# Bind scope-aware trigger creation without bloating the dataclass handler type.
def call_tool(tool: Tool, client: EngineClient, args: dict, scopes: frozenset[str]) -> Any:
    if tool.name == "create_route":
        return _create_route(client, args, scopes)
    if tool.name == "create_schedule":
        return _create_schedule(client, args, scopes)
    return tool.handler(client, args)
