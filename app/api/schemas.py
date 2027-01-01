"""OpenAPI 3.1 shapes for endpoints that validate raw JSON inside services."""
from app.notifications import EVENT_TYPES
from app.routes.service import ALLOWED_HTTP_METHODS
from app.scheduler.service import MISFIRE_POLICIES, OVERLAP_POLICIES
from app.task_engine.parser import VALID_TRIGGER_TYPES
from app.task_engine.validator import CONFIG_KEYS_BY_TYPE, NODE_ID_RE, SEMVER_RE, TASK_ID_RE

TEXT = {"type": "string"}
BOOL = {"type": "boolean"}
INT = {"type": "integer"}
OBJECT = {"type": "object"}
VERSION = {**TEXT, "pattern": SEMVER_RE.pattern}
NODE_ID = {**TEXT, "pattern": NODE_ID_RE.pattern}


def ref(name):
    return {"$ref": "#/components/schemas/" + name}


def obj(required=(), **properties):
    schema = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return schema


def array(item):
    return {"type": "array", "items": item}


def choices(values):
    return {**TEXT, "enum": sorted(values)}


def node_schemas():
    required = {
        "method": ["method_id", "method_version"], "condition.if": ["expression"],
        "condition.case": ["cases"], "loop": ["mode", "max_iterations"],
        "parallel": ["branches"], "parallel.join": ["parallel_id"],
        "subflow": ["task_id", "task_version"],
    }
    fields = dict(
        method_id=TEXT, method_version=VERSION, inputs=OBJECT, retry=OBJECT,
        task_id=TEXT, task_version=VERSION, mode=choices(["for_each", "while", "do_while"]),
        max_iterations={**INT, "minimum": 1}, branches=array(obj(
            ["branch_id", "entry_node_id"], branch_id=TEXT, entry_node_id=NODE_ID)),
        parallel_id=NODE_ID, wait_policy=choices(["all"]), cases=array(OBJECT),
        expression={"description": "Predicate or case expression in the task expression language."},
        collection={"description": "Collection for for_each. Conditional loops require dc1."},
        item_variable=TEXT, index_variable=TEXT, default=BOOL,
    )
    result = {}
    mapping = {}
    for kind, keys in CONFIG_KEYS_BY_TYPE.items():
        name = kind.title().replace(".", "") + "Node"
        config = obj(required.get(kind, ()), **{key: fields.get(key, {}) for key in sorted(keys)})
        if kind == "loop":
            config["properties"].update(condition={}, collect=BOOL, initial_state={}, update_state=OBJECT)
        result[name] = obj(["node_id", "node_type", "config"], node_id=NODE_ID,
                           node_type={**TEXT, "const": kind}, name=TEXT, config=config)
        mapping[kind] = ref(name)["$ref"]
    result["TaskNode"] = {
        "oneOf": [{"$ref": uri} for uri in mapping.values()],
        "discriminator": {"propertyName": "node_type", "mapping": mapping},
    }
    return result


TASK_SAMPLE = {
    "task_id": "first_task", "name": "First task", "version": "1.0.0",
    "entry_node_id": "start", "trigger_types": ["api", "webhook", "schedule"],
    "nodes": [{"node_id": kind, "node_type": kind, "config": {}} for kind in ("start", "end")],
    "edges": [{"source": "start", "target": "end"}],
}
TARGET = {"task_id": "first_task", "task_version": "1.0.0", "enabled": False}
EXAMPLES = {
    "TaskDefinition": TASK_SAMPLE, "TaskValidation": TASK_SAMPLE,
    "RouteDefinition": {**TARGET, "name": "Inbound", "path": "inbound", "http_method": "POST"},
    "ScheduleDefinition": {**TARGET, "name": "Daily", "cron_expression": "0 9 * * *", "timezone": "UTC"},
    "RunRequest": {"input": {}},
}


def schemas():
    enabled = {**BOOL, "default": True}
    target = dict(name=TEXT, task_id=TEXT, task_version=VERSION, enabled=enabled)
    route = dict(**target, path={**TEXT, "description": "Relative to /webhooks/."},
                 http_method=choices(ALLOWED_HTTP_METHODS), config=OBJECT)
    schedule = dict(**target, cron_expression={**TEXT, "description": "Five-field cron expression."},
                    timezone={**TEXT, "default": "UTC", "description": "IANA time zone."},
                    input=OBJECT, misfire_policy=choices(MISFIRE_POLICIES),
                    overlap_policy=choices(OVERLAP_POLICIES))
    subscription = dict(name=TEXT, url={**TEXT, "format": "uri"}, enabled=enabled,
                        event_types={**array(choices(EVENT_TYPES)), "uniqueItems": True, "minItems": 1},
                        secret_name=TEXT)
    task = ref("TaskDefinition")
    mode = choices(["draft", "publish"])
    return {
        **node_schemas(),
        "TaskDefinition": {
            **obj(["task_id", "name", "version", "entry_node_id", "nodes", "edges"],
                  task_id={**TEXT, "pattern": TASK_ID_RE.pattern}, name=TEXT, version=VERSION,
                  description=TEXT, entry_node_id=NODE_ID, input_schema=OBJECT, output_schema=OBJECT,
                  settings=OBJECT, metadata=OBJECT, trigger_types=array(choices(VALID_TRIGGER_TYPES)),
                  nodes=array(ref("TaskNode")), edges=array(ref("TaskEdge"))),
            "additionalProperties": False,
        },
        "TaskEdge": obj(["source", "target"], source=NODE_ID, target=NODE_ID,
                        source_port={**TEXT, "default": "out"}, target_port={**TEXT, "default": "in"}),
        "TaskValidation": {"anyOf": [task, obj(["definition"], definition=task, mode=mode),
                                     obj(["task"], task=task, mode=mode)]},
        "TaskVersion": obj(["task_id", "version", "status", "definition"], task_id=TEXT,
                           version=VERSION, status=TEXT, definition=task, definition_hash=TEXT, revision=INT),
        "ValidationResult": obj(["valid", "mode", "errors"], valid=BOOL, mode=mode, errors=array(OBJECT)),
        "RunRequest": obj(input=OBJECT, allow_side_effects=BOOL),
        "RunResult": obj(["run", "duplicate"], run=OBJECT, duplicate=BOOL, idempotency={}),
        "RouteDefinition": obj(["name", "path", "http_method", "task_id", "task_version"], **route),
        "RouteUpdate": obj(**route),
        "Route": obj(["route_id"], **route, route_id=TEXT, webhook_path=TEXT, revision=INT),
        "ScheduleDefinition": obj(["name", "cron_expression", "task_id", "task_version"], **schedule),
        "ScheduleUpdate": obj(**schedule),
        "Schedule": obj(["schedule_id"], **schedule, schedule_id=TEXT, revision=INT),
        "SubscriptionDefinition": obj(["name", "url", "event_types"], **subscription),
        "SubscriptionUpdate": obj(**subscription),
        "Subscription": obj(["subscription_id"], **subscription, subscription_id=TEXT),
        "PluginManifest": {
            **obj(["plugin_id", "name", "version", "engine_api_version"], plugin_id=TEXT,
                  name=TEXT, version=VERSION, engine_api_version=TEXT, manifest_version=INT,
                  methods=array(obj(["method_id", "version", "entrypoint"], method_id=TEXT,
                                    version=VERSION, entrypoint=TEXT, input_schema=OBJECT, output_schema=OBJECT)),
                  functions=array(OBJECT)),
            "description": "manifest.json inside a plugin ZIP. Export methods or revision 2 functions.",
        },
        "ServiceInfo": obj(["name", "description", "version", "api_version", "links"],
                           name=TEXT, description=TEXT, version=TEXT, api_version=TEXT, links=OBJECT),
        "InstanceMetadata": obj(name=TEXT, engine_version=TEXT, engine_api_version=TEXT,
                                api_version=TEXT, features={**OBJECT, "additionalProperties": BOOL},
                                discovery={**OBJECT, "additionalProperties": TEXT},
                                node_types=array(TEXT), trigger_types=array(TEXT)),
        "Page": obj(["items", "total", "page", "page_size"], items=array(OBJECT),
                    total=INT, page=INT, page_size=INT),
        "ErrorResponse": obj(["success", "data", "error"], success={"const": False},
                             data={"type": "null"}, error=obj(["code", "message", "details"],
                             code=TEXT, message=TEXT, details=array({}))),
    }
