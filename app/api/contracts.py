"""Describe raw-request handlers without changing admission, validation or execution."""
from functools import lru_cache

from app.api.discovery import PREFIX
from app.api.schemas import BOOL, EXAMPLES, INT, OBJECT, TEXT, array, choices, obj, ref, schemas

TASK = "/tasks/{task_id}/versions/{version}"
RUN = "/runs/{run_id}"
ROUTE = "/routes/{route_id}"
SCHEDULE = "/schedules/{schedule_id}"
SUB = "/event-subscriptions/{subscription_id}"
PLUGIN = "/plugins/{plugin_id}"
RESOURCES = PLUGIN + "/versions/{version}/resources"
RUN_ACTIONS = {TASK + "/run", RUN + "/rerun", SCHEDULE + "/run"}
PAGED = {"/tasks", "/runs", "/routes", "/schedules", "/event-subscriptions", "/functions",
         "/methods", "/plugins", "/secrets", "/artifacts", RUN + "/nodes"}
CREATES = {"/tasks", "/tasks/import", "/plugins/upload", "/routes", "/schedules",
           "/event-subscriptions", "/artifacts", "/secrets"}
INPUTS = {
    "/tasks": "TaskDefinition", "/tasks/import": "TaskDefinition", TASK: "TaskDefinition",
    "/tasks/validate": "TaskValidation", TASK + "/run": "RunRequest",
    "/routes": "RouteDefinition", ROUTE: "RouteUpdate",
    "/schedules": "ScheduleDefinition", SCHEDULE: "ScheduleUpdate",
    "/event-subscriptions": "SubscriptionDefinition", SUB: "SubscriptionUpdate",
    "/testing/run": obj(["test_id"], test_id=TEXT),
    "/secrets": obj(["name", "value"], name=TEXT, value={**TEXT, "writeOnly": True}),
    "/secrets/{name}": obj(["value"], value={**TEXT, "writeOnly": True}),
    "/functions/preview": obj(["expression", "input", "timezone", "instant"],
                              expression=TEXT, input=OBJECT, timezone=TEXT, instant=TEXT),
    "/cron/preview": obj(["cron_expression"], cron_expression=TEXT, timezone=TEXT,
                         count={**INT, "minimum": 1, "maximum": 50, "default": 5}, **{"from": TEXT}),
    "/runs/batch-cancel": obj(["run_ids"], run_ids={**array(TEXT), "minItems": 1,
                                                     "maxItems": 100, "uniqueItems": True}),
    RUN + "/signals": obj(["signal_name"], signal_name=TEXT, payload={}, signal_id=TEXT),
    RUN + "/resume": obj(confirm_side_effect=BOOL, allow_side_effect_retry=BOOL),
    RUN + "/rerun": obj(input=OBJECT), SCHEDULE + "/run": obj(input=OBJECT),
    ROUTE + "/test": obj(body={}, query=OBJECT, headers=OBJECT),
    TASK + "/nodes/{node_id}/test": obj(inputs=OBJECT, context=OBJECT, allow_side_effects=BOOL),
    RESOURCES + "/preview": obj(include={}, prune=BOOL),
    RESOURCES + "/apply": obj(include={}, prune=BOOL, plan_id=TEXT),
    "/debug/db/query": obj(["sql"], db=choices(["engine", "business"]), sql=TEXT, params={}, limit=INT),
}
OPTIONAL = RUN_ACTIONS | {RUN + "/resume", TASK + "/nodes/{node_id}/test", ROUTE + "/test",
                          RESOURCES + "/preview", RESOURCES + "/apply", SUB}
OUTPUTS = {
    "/": "ServiceInfo", PREFIX: "ServiceInfo", "/meta": "InstanceMetadata",
    "/tasks": "TaskVersion", "/tasks/import": "TaskVersion", TASK: "TaskVersion",
    TASK + "/publish": "TaskVersion", TASK + "/deprecate": "TaskVersion",
    "/tasks/validate": "ValidationResult", "/routes": "Route", ROUTE: "Route",
    "/schedules": "Schedule", SCHEDULE: "Schedule",
    "/event-subscriptions": "Subscription", SUB: "Subscription",
    **{path: "RunResult" for path in RUN_ACTIONS},
}
FILTERS = {
    "/runs": "status task_id task_version parent_run_id trigger_source run_id run_kind",
    "/methods": "method_id plugin_id provider_type status version",
    "/plugins": "status plugin_id", "/routes": "task_id enabled", "/schedules": "task_id enabled",
    "/artifacts": "run_id", "/audit": "actor action resource_type resource_id",
    "/events": "event_type run_id task_id since", RUN + "/logs": "level node_id",
    RUN + "/events": "event_type node_id", SCHEDULE + "/events": "event_type",
}
DESCRIPTIONS = {
    "/tasks": "Save a new draft. Publish the version before using it with a route or schedule.",
    "/tasks/validate": "Check a raw definition or a wrapper with definition and mode. No draft is saved.",
    TASK + "/run": "Start a published version. In draft mode, side effects require explicit opt-in.",
    "/routes": "Bind a published version supporting webhook triggers. Omit the /webhooks/ prefix in path.",
    "/schedules": "Bind a published version supporting schedule triggers. The default timezone is UTC.",
    "/plugins/upload": "Upload a trusted ZIP containing manifest.json (PluginManifest). Enable separately.",
}


def parameter(op, name, schema=TEXT, *, location="query", required=False):
    op.setdefault("parameters", []).append({"name": name, "in": location,
                                            "required": required, "schema": schema})


def describe_parameters(op, path, verb, settings):
    if verb == "get":
        if path in PAGED or path.endswith("/usages"):
            parameter(op, "page", {**INT, "default": 1, "minimum": 1})
            parameter(op, "page_size", {**INT, "default": 20, "minimum": 1, "maximum": 500})
        for key in FILTERS.get(path, "").split():
            parameter(op, key)
        if path in {"/audit", "/events", RUN + "/logs", RUN + "/events",
                    SCHEDULE + "/events", SUB + "/deliveries"}:
            parameter(op, "after_id", INT)
            parameter(op, "limit", INT)
        if path == TASK + "/diff":
            parameter(op, "against", required=True)
        if path.startswith("/debug/db/tables"):
            parameter(op, "db", choices(["engine", "business"]))
    if path in RUN_ACTIONS:
        parameter(op, "Idempotency-Key", {**TEXT, "maxLength": 255}, location="header")
    if path == TASK + "/run":
        parameter(op, "mode", {**choices(["draft", "published"]), "default": "published"})
    if path == "/tasks/validate":
        parameter(op, "mode", {**choices(["draft", "publish"]), "default": "draft"})
    if verb in {"put", "delete", "post"} and (
        path in {TASK, ROUTE, SCHEDULE, SUB, "/secrets/{name}", TASK + "/publish", TASK + "/deprecate"}
        or path in {base + action for base in (ROUTE, SCHEDULE) for action in ("/enable", "/disable")}
    ):
        parameter(op, "If-Match", {**TEXT, "example": '"1"'}, location="header",
                  required=settings.require_if_match and verb != "delete")


def describe_body(op, path, verb):
    if path in {PLUGIN + suffix for suffix in ("", "/enable", "/disable", "/uninstall")} and verb != "get":
        parameter(op, "version")
        op["description"] = "Supply version in the query or as a JSON field."
        op["requestBody"] = {"required": False, "content": {"application/json": {"schema": obj(version=TEXT)}}}
        return
    if verb not in {"post", "put", "patch"}:
        return
    if path in DESCRIPTIONS:
        op["description"] = DESCRIPTIONS[path]
    if path == "/artifacts":
        upload = obj(["file"], file={**TEXT, "format": "binary"}, name=TEXT, ttl_seconds=INT, run_id=TEXT)
        op["requestBody"] = {"required": True, "content": {"multipart/form-data": {"schema": upload}}}
        return
    body = INPUTS.get(path)
    if body is None:
        return
    media = {"schema": ref(body) if isinstance(body, str) else body}
    if isinstance(body, str) and body in EXAMPLES:
        media["example"] = EXAMPLES[body]
    op["requestBody"] = {"required": path not in OPTIONAL, "content": {"application/json": media}}


def json_response(description, schema):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def describe_responses(op, path, verb):
    if path.endswith("/stream"):
        success = {"description": "Server-sent events", "content": {"text/event-stream": {}}}
    elif path == "/artifacts/{artifact_id}/content":
        success = {"description": "Artifact bytes", "content": {"*/*": {}}}
    else:
        result = OUTPUTS.get(path) if verb != "delete" else None
        if verb == "get" and (path in PAGED or path.endswith("/usages")):
            result = "Page"
        envelope = obj(["success", "data", "error"], success={"const": True},
                       data=ref(result) if result else {}, error={"type": "null"})
        success = json_response("Success", envelope)
    codes = ["200"]
    if verb == "post":
        if path in CREATES:
            codes = ["201"]
        elif path in RUN_ACTIONS or path == RESOURCES + "/apply":
            codes = ["200", "201"]
        elif path == "/testing/run":
            codes = ["202"]
    responses = {code: success for code in codes}
    responses["default"] = json_response("Engine error with code, message and details", ref("ErrorResponse"))
    if "security" in op:
        responses["401"] = json_response("Admin token missing or invalid", ref("ErrorResponse"))
    if path in INPUTS and verb != "get":
        responses["400"] = json_response("Invalid request", ref("ErrorResponse"))
        responses["422"] = json_response("Validation failed", ref("ErrorResponse"))
    op["responses"] = responses


def install_openapi(app, settings):
    generate = app.openapi

    @lru_cache(maxsize=1)
    def document():
        spec = generate()
        components = spec.setdefault("components", {})
        components.setdefault("schemas", {}).update(schemas())
        components["securitySchemes"] = {"AdminBearer": {
            "type": "http", "scheme": "bearer",
            "description": "Admin token for management requests when authentication is enabled.",
        }}
        for url, operations in list(spec["paths"].items()):
            if (url == "/metrics" and not settings.metrics_enabled
                    or url.startswith("/debug/db/") and not settings.debug_db_api
                    or url.startswith("/debug/db/business/") and not settings.debug_db_write):
                del spec["paths"][url]
                continue
            for verb, op in operations.items():
                if url.startswith((PREFIX + "/", "/debug/db/")) or (url == "/metrics" and not settings.metrics_public):
                    op["security"] = [{"AdminBearer": []}]
                    if not settings.admin_token:
                        op["security"].append({})
                if url == "/metrics":
                    op["responses"]["200"] = {"description": "Metrics", "content": {"text/plain": {}}}
                    continue
                if url.startswith(("/webhooks/", "/webhook-streams/", "/assets/")):
                    op["description"] = ("Authentication and response format depend on the configured route."
                                         if url.startswith("/webhooks/") else "Returns resource content.")
                    op["responses"]["200"] = {"description": "Resource response", "content": {"*/*": {}}}
                    continue
                path = url.removeprefix(PREFIX + "/")
                path = "/" + path if path != url else url
                if not op.get("tags"):
                    op["tags"] = [path.split("/")[1]]
                describe_parameters(op, path, verb, settings)
                describe_body(op, path, verb)
                describe_responses(op, path, verb)
        return spec

    app.openapi = document
