"""Built-in Methods: core.log, core.delay, core.json_transform, core.db_query, core.db_execute."""
from __future__ import annotations

from typing import Any

from app.core.errors import EngineError, METHOD_BUSINESS_ERROR
from app.methods.base import BaseMethod, MethodContext, MethodCancelled
from app.storage.business import BusinessDataAccess


class LogMethod(BaseMethod):
    method_id = "core.log"
    version = "1.0.0"
    name = "Log"
    description = "Write a structured log line associated with the current Run / Node execution."
    input_schema = {
        "type": "object",
        "required": ["message"],
        "properties": {
            "message": {"type": "string"},
            "level": {"type": "string", "enum": ["debug", "info", "warning", "error"]},
            "data": {},
        },
    }
    output_schema = {
        "type": "object",
        "required": ["logged", "message", "level"],
        "properties": {"logged": {"type": "boolean"}, "message": {"type": "string"}, "level": {"type": "string"}},
    }
    timeout = 5.0
    idempotency = "none"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        level = str(inputs.get("level") or "info").lower()
        context.log(inputs["message"], level=level, data=inputs.get("data"))
        return {"logged": True, "message": inputs["message"], "level": level}


class DelayMethod(BaseMethod):
    method_id = "core.delay"
    version = "1.0.0"
    name = "Delay"
    description = "Sleep for a number of seconds; wakes up early on cooperative cancellation."
    input_schema = {
        "type": "object",
        "required": ["seconds"],
        "properties": {"seconds": {"type": "number", "minimum": 0, "maximum": 3600}},
    }
    output_schema = {
        "type": "object",
        "required": ["slept_seconds"],
        "properties": {"slept_seconds": {"type": "number"}},
    }
    timeout = 3600.0
    idempotency = "none"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        seconds = float(inputs["seconds"])
        if seconds < 0:
            raise EngineError(METHOD_BUSINESS_ERROR, "seconds must be >= 0")
        if seconds > 3600:
            raise EngineError(METHOD_BUSINESS_ERROR, "seconds must be <= 3600")
        await context.sleep(seconds, step=0.02)
        return {"slept_seconds": seconds}


def _dig(data: Any, path: str, strict: bool) -> Any:
    cur = data
    for seg in str(path).split("."):
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit() and 0 <= int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            if strict:
                raise EngineError(METHOD_BUSINESS_ERROR, f"path '{path}' not found in data", details=[{"path": path, "missing": seg}])
            return None
    return cur


class JsonTransformMethod(BaseMethod):
    method_id = "core.json_transform"
    version = "1.0.0"
    name = "JSON Transform"
    description = "Deterministic JSON data extraction / remapping: either `mapping` ({out_field: dot_path}), `extract` (single dot path), or pass-through `data`."
    input_schema = {
        "type": "object",
        "required": ["data"],
        "properties": {
            "data": {},
            "extract": {"type": "string"},
            "mapping": {"type": "object"},
            "strict": {"type": "boolean"},
        },
    }
    output_schema = {"type": "object"}
    timeout = 10.0
    idempotency = "none"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        data = inputs.get("data")
        strict = bool(inputs.get("strict", False))
        mapping = inputs.get("mapping")
        if isinstance(mapping, dict):
            return {str(k): _dig(data, str(v), strict) for k, v in mapping.items()}
        if inputs.get("extract") is not None:
            return {"value": _dig(data, str(inputs["extract"]), strict)}
        return {"data": data}


class DbQueryMethod(BaseMethod):
    method_id = "core.db_query"
    version = "1.0.0"
    name = "DB Query"
    description = "Run a read-only SELECT against the isolated business database through the controlled data access gateway."
    input_schema = {
        "type": "object",
        "required": ["sql"],
        "properties": {
            "sql": {"type": "string", "minLength": 1},
            "params": {"type": "array"},
        },
    }
    output_schema = {
        "type": "object",
        "required": ["rows", "row_count", "columns"],
        "properties": {"rows": {"type": "array"}, "row_count": {"type": "integer"}, "columns": {"type": "array"}},
    }
    timeout = 30.0
    idempotency = "none"
    side_effect = False

    def __init__(self, business: BusinessDataAccess, settings=None) -> None:
        self._settings = settings
        self._business = business

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        bounded = getattr(self._business, "query_bounded", None)
        if bounded and self._settings:
            import asyncio
            return await asyncio.to_thread(bounded, inputs["sql"], inputs.get("params"),
                                           self._settings.max_inline_output_bytes, context.raise_if_cancelled)
        return self._business.query(inputs["sql"], inputs.get("params"))


class DbExecuteMethod(BaseMethod):
    method_id = "core.db_execute"
    version = "1.0.0"
    name = "DB Execute"
    description = "Run a single INSERT/UPDATE/DELETE/REPLACE/CREATE TABLE/CREATE INDEX statement against the isolated business database."
    input_schema = {
        "type": "object",
        "required": ["sql"],
        "properties": {
            "sql": {"type": "string", "minLength": 1},
            "params": {"type": "array"},
        },
    }
    output_schema = {
        "type": "object",
        "required": ["row_count", "last_insert_id"],
        "properties": {"row_count": {"type": "integer"}},
    }
    timeout = 30.0
    idempotency = "none"
    side_effect = True

    def __init__(self, business: BusinessDataAccess) -> None:
        self._business = business

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        return self._business.execute(inputs["sql"], inputs.get("params"))


class FieldMapping(JsonTransformMethod):
    version = "1.1.0"
    name = "Map fields"
    description = "Map one object or a batch using ordered path candidates"
    input_schema = {"type":"object","required":["data","field_mapping"],"additionalProperties":False,
                    "properties":{"data":{},"field_mapping":{"type":"object"}}}

    async def execute(self,context,inputs):
        from app.functions.builtin import map_fields
        from app.methods.base import MethodBusinessError
        try:
            return {"value":map_fields(inputs["data"],inputs["field_mapping"])}
        except EngineError as exc:
            raise MethodBusinessError(exc.code,exc.message,exc.details) from exc
