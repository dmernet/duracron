"""HTTP Route management and Webhook request mapping (spec 9.4, 9.5)."""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import text

from app.core.errors import (
    INVALID_REQUEST,
    ROUTE_CONFLICT,
    ROUTE_INVALID,
    ROUTE_NOT_FOUND,
    EngineError,
)
from app.core.utils import json_dumps, json_loads, new_id, now_ts, ts_to_iso
from app.storage.database import DatabaseBackend
from app.audit import record_audit as _record_audit

ALLOWED_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.\-~]+$")


def _check_revision(if_match: Optional[int], current: int, resource_type: str, resource_id: str) -> None:
    from app.core.errors import REVISION_CONFLICT

    if if_match is not None and if_match != current:
        raise EngineError(
            REVISION_CONFLICT,
            "If-Match revision does not match the current resource revision",
            details={
                "resource_type": resource_type, "resource_id": resource_id,
                "expected_revision": if_match, "current_revision": current,
            },
        )


def normalize_route_path(value: Any) -> str:
    if not isinstance(value, str):
        raise EngineError(ROUTE_INVALID, "Route path must be a string", details=[{"field": "path"}])
    p = value.strip()
    if not p:
        raise EngineError(ROUTE_INVALID, "Route path must not be empty", details=[{"field": "path"}])
    if "?" in p or "#" in p or "\\" in p or "\x00" in p:
        raise EngineError(ROUTE_INVALID, "Route path contains illegal characters", details=[{"field": "path", "path": value}])
    p = p.strip("/")
    if not p:
        raise EngineError(ROUTE_INVALID, "Route path must not be empty", details=[{"field": "path"}])
    if len(p) > 400:
        raise EngineError(ROUTE_INVALID, "Route path is too long", details=[{"field": "path"}])
    segments = p.split("/")
    for seg in segments:
        if seg in ("", ".", "..") or not _PATH_SEGMENT_RE.match(seg):
            raise EngineError(
                ROUTE_INVALID,
                f"Route path contains an invalid segment: {seg!r}",
                details=[{"field": "path", "path": value}],
            )
    return p


def _route_from_row(row: Any) -> dict:
    m = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    return {
        "route_id": m["route_id"],
        "name": m["name"],
        "path": m["path"],
        "http_method": m["http_method"],
        "task_id": m["task_id"],
        "task_version": m["task_version"],
        "enabled": bool(int(m.get("enabled") or 0)),
        "config": json_loads(m.get("config_json"), {}) or {},
        "revision": m.get("revision", 1),
        "created_by": m.get("created_by"),
        "updated_by": m.get("updated_by"),
        "webhook_path": f"/webhooks/{m['path']}",
        "created_at": ts_to_iso(m.get("created_at")),
        "updated_at": ts_to_iso(m.get("updated_at")),
    }


ROUTE_CONFIG_KEYS = {
    "input_mapping", "auth", "ip_allowlist", "rate_limit",
    "response_timeout_seconds", "default_responses",
}
AUTH_TYPES = {"none", "header", "hmac_sha256"}
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def _config_error(field: str, code: str, message: str) -> dict:
    return {"field": field, "code": code, "message": message}


def _validate_config(config: Any) -> dict:
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise EngineError(ROUTE_INVALID, "Route config must be an object", details=[{"field": "config"}])
    unknown = sorted(set(config.keys()) - ROUTE_CONFIG_KEYS)
    if unknown:
        raise EngineError(ROUTE_INVALID, f"Unknown route config key(s): {', '.join(unknown)}",
                          details=[_config_error(f"config.{k}", "UNKNOWN_FIELD", "unknown config field") for k in unknown])
    if "input_mapping" in config and config["input_mapping"] is not None and not isinstance(config["input_mapping"], dict):
        raise EngineError(ROUTE_INVALID, "config.input_mapping must be an object",
                          details=[{"field": "config.input_mapping"}])
    errors: list[dict] = []
    # auth
    auth = config.get("auth")
    if auth is not None:
        if not isinstance(auth, dict):
            errors.append(_config_error("config.auth", "INVALID", "auth must be an object"))
        else:
            atype = auth.get("type", "none")
            if atype not in AUTH_TYPES:
                errors.append(_config_error("config.auth.type", "INVALID",
                                            f"auth.type must be one of {sorted(AUTH_TYPES)}"))
            allowed_auth = {"type", "header", "secret_name", "prefix", "timestamp_header", "tolerance_seconds"}
            unknown_auth = sorted(set(auth.keys()) - allowed_auth)
            if unknown_auth:
                errors.append(_config_error("config.auth", "UNKNOWN_FIELD",
                                            f"unknown auth field(s): {', '.join(unknown_auth)}"))
            if atype in ("header", "hmac_sha256"):
                hname = auth.get("header")
                if not isinstance(hname, str) or not _HEADER_NAME_RE.match(hname):
                    errors.append(_config_error("config.auth.header", "INVALID", "auth.header is invalid"))
                if not isinstance(auth.get("secret_name"), str):
                    errors.append(_config_error("config.auth.secret_name", "INVALID", "auth.secret_name is required"))
                if "timestamp_header" in auth:
                    th = auth["timestamp_header"]
                    if not isinstance(th, str) or not _HEADER_NAME_RE.match(th):
                        errors.append(_config_error("config.auth.timestamp_header", "INVALID",
                                                    "auth.timestamp_header is invalid"))
                    tol = auth.get("tolerance_seconds", 300)
                    if not isinstance(tol, int) or isinstance(tol, bool) or tol < 1 or tol > 3600:
                        errors.append(_config_error("config.auth.tolerance_seconds", "INVALID",
                                                    "tolerance_seconds must be 1-3600"))
                elif "tolerance_seconds" in auth:
                    errors.append(_config_error("config.auth.tolerance_seconds", "INVALID",
                                                "tolerance_seconds requires timestamp_header"))
                if isinstance(auth.get("prefix"), str) and any(c.isspace() for c in auth["prefix"]):
                    errors.append(_config_error("config.auth.prefix", "INVALID", "prefix must not contain whitespace"))
    # ip_allowlist
    allowlist = config.get("ip_allowlist")
    if allowlist is not None:
        if not isinstance(allowlist, list) or len(allowlist) > 100:
            errors.append(_config_error("config.ip_allowlist", "INVALID", "ip_allowlist must be an array (<=100)"))
        else:
            for entry in allowlist:
                try:
                    import ipaddress
                    ipaddress.ip_network(str(entry), strict=False)
                except ValueError:
                    errors.append(_config_error("config.ip_allowlist", "INVALID", f"invalid CIDR: {entry}"))
    # rate_limit
    rate_limit = config.get("rate_limit")
    if rate_limit is not None:
        if not isinstance(rate_limit, dict) or set(rate_limit.keys()) != {"requests_per_minute"}:
            errors.append(_config_error("config.rate_limit", "INVALID", "rate_limit must be {requests_per_minute: int}"))
        else:
            rpm = rate_limit["requests_per_minute"]
            if not isinstance(rpm, int) or isinstance(rpm, bool) or rpm < 0 or rpm > 100000:
                errors.append(_config_error("config.rate_limit.requests_per_minute", "INVALID",
                                            "requests_per_minute must be 0-100000"))
    # response_timeout_seconds
    rts = config.get("response_timeout_seconds")
    if rts is not None:
        if not isinstance(rts, int) or isinstance(rts, bool) or rts < 1 or rts > 300:
            errors.append(_config_error("config.response_timeout_seconds", "INVALID",
                                        "response_timeout_seconds must be 1-300"))
    # default_responses
    default_responses = config.get("default_responses")
    if default_responses is not None:
        if not isinstance(default_responses, dict):
            errors.append(_config_error("config.default_responses", "INVALID", "default_responses must be an object"))
        else:
            allowed_dr = {"success", "error", "timeout"}
            for key, val in default_responses.items():
                if key not in allowed_dr:
                    errors.append(_config_error(f"config.default_responses.{key}", "UNKNOWN_FIELD",
                                                "unknown default_responses key"))
                    continue
                if not isinstance(val, dict):
                    errors.append(_config_error(f"config.default_responses.{key}", "INVALID",
                                                "default response entry must be an object"))
                    continue
                from app.http_modes import check_config
                try:
                    check_config(val, default=True)
                except EngineError as exc:
                    errors.append(_config_error(f"config.default_responses.{key}", exc.code, exc.message))
                sc = val.get("status_code")
                if not isinstance(sc, int) or isinstance(sc, bool) or sc < 100 or sc > 599:
                    errors.append(_config_error(f"config.default_responses.{key}.status_code", "INVALID",
                                                "status_code must be 100-599"))
                if "headers" in val and (not isinstance(val["headers"], dict)):
                    errors.append(_config_error(f"config.default_responses.{key}.headers", "INVALID",
                                                "headers must be an object"))
    if errors:
        raise EngineError(ROUTE_INVALID, "Route config is invalid", details=errors)
    from app.references import forbidden_artifact_findings, forbidden_secret_findings

    findings = forbidden_secret_findings(config, "config")
    if findings:
        raise EngineError(ROUTE_INVALID, "Route config contains forbidden $secret references", details=findings)
    findings = forbidden_artifact_findings(config, "config")
    if findings:
        raise EngineError(ROUTE_INVALID, "Route config contains forbidden $artifact references", details=findings)
    return config


class RouteService:
    def __init__(self, db: DatabaseBackend, settings: Any, task_service: Any) -> None:
        self.db = db
        self.settings = settings
        self.task_service = task_service

    def _get_row(self, conn: Any, route_id: str) -> dict:
        row = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
        if row is None:
            raise EngineError(ROUTE_NOT_FOUND, f"Route not found: {route_id}", details=[{"route_id": route_id}])
        return dict(row._mapping)

    def _validate_payload(self, data: dict, *, existing: Optional[dict] = None) -> dict:
        if not isinstance(data, dict):
            raise EngineError(ROUTE_INVALID, "Route payload must be an object", details=[])
        fields = {"name", "path", "http_method", "task_id", "task_version", "enabled", "config"}
        unknown = sorted(set(data.keys()) - fields)
        if unknown:
            raise EngineError(ROUTE_INVALID, f"Unknown route field(s): {', '.join(unknown)}",
                              details=[{"field": k, "code": "UNKNOWN_FIELD"} for k in unknown])
        merged = dict(existing or {})
        merged.update(data)
        errors: list[dict] = []
        name = merged.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append({"field": "name", "code": "REQUIRED", "message": "name is required"})
        path = normalize_route_path(merged.get("path")) if merged.get("path") is not None else None
        method = merged.get("http_method")
        if not isinstance(method, str) or method.upper() not in ALLOWED_HTTP_METHODS:
            errors.append({"field": "http_method", "code": "INVALID",
                           "message": f"http_method must be one of {sorted(ALLOWED_HTTP_METHODS)}"})
            method_upper = None
        else:
            method_upper = method.upper()
        for f in ("task_id", "task_version"):
            if not isinstance(merged.get(f), str) or not merged.get(f):
                errors.append({"field": f, "code": "REQUIRED", "message": f"{f} is required"})
        enabled = merged.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append({"field": "enabled", "code": "INVALID", "message": "enabled must be a boolean"})
        try:
            config = _validate_config(merged.get("config"))
            from app.http_modes import prepare
            for entry in (config.get("default_responses") or {}).values():
                prepare(entry, self.settings)
        except EngineError as exc:
            errors.append({"field": "config", "code": "INVALID", "message": exc.message})
            config = {}
        if errors:
            raise EngineError(ROUTE_INVALID, "Route definition is invalid", details=errors)
        return {
            "name": name.strip(),
            "path": path,
            "http_method": method_upper,
            "task_id": merged["task_id"],
            "task_version": merged["task_version"],
            "enabled": enabled,
            "config": config,
        }

    def _check_task_binding(self, task_id: str, task_version: str, method: str) -> None:
        # validates task/version exists, is published and allows the webhook trigger type
        _, task = self.task_service.get_runnable_version(task_id, task_version, trigger_type="webhook")
        if method not in ("GET","POST") and any(n.get("config",{}).get("body_mode") in ("stream","sse") for n in task.nodes.values()):
            raise EngineError(ROUTE_INVALID, "Live responses require GET or POST")

    def create_route(self, data: Any, *, actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
        clean = self._validate_payload(data)
        self._check_task_binding(clean["task_id"], clean["task_version"], clean["http_method"])
        now = now_ts()
        route_id = new_id("rte_")
        with self.db.transaction() as conn:
            conflict = conn.execute(
                text("SELECT route_id FROM routes WHERE path=:p AND http_method=:m"),
                {"p": clean["path"], "m": clean["http_method"]},
            ).fetchone()
            if conflict is not None:
                raise EngineError(
                    ROUTE_CONFLICT,
                    f"Route already exists for {clean['http_method']} /webhooks/{clean['path']}",
                    details=[{"path": clean["path"], "http_method": clean["http_method"],
                              "existing_route_id": conflict._mapping["route_id"]}],
                )
            conn.execute(
                text(
                    "INSERT INTO routes (route_id, name, path, http_method, task_id, task_version, enabled,"
                    " config_json, created_at, updated_at, revision, created_by, updated_by)"
                    " VALUES (:rid, :name, :path, :method, :tid, :tver, :enabled, :cfg, :now, :now, 1, :actor, :actor)"
                ),
                {"rid": route_id, "name": clean["name"], "path": clean["path"], "method": clean["http_method"],
                 "tid": clean["task_id"], "tver": clean["task_version"],
                 "enabled": 1 if clean["enabled"] else 0, "cfg": json_dumps(clean["config"]),
                 "now": now, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "ROUTE_CREATE", "route", route_id)
            row = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
            return _route_from_row(row)

    def list_routes(self, *, page: int = 1, page_size: int = 20, filters: Optional[dict] = None) -> dict:
        filters = filters or {}
        where: list[str] = []
        params: dict[str, Any] = {}
        if filters.get("task_id"):
            where.append("task_id = :task_id")
            params["task_id"] = filters["task_id"]
        if filters.get("enabled") is not None and filters.get("enabled") != "":
            ev = str(filters["enabled"]).lower() in ("1", "true", "yes")
            where.append("enabled = :enabled")
            params["enabled"] = 1 if ev else 0
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            total = conn.execute(text(f"SELECT COUNT(*) AS c FROM routes{clause}"), params).fetchone()._mapping["c"]
            rows = conn.execute(
                text(f"SELECT * FROM routes{clause} ORDER BY created_at ASC, route_id ASC LIMIT :limit OFFSET :offset"),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [_route_from_row(r) for r in rows]}

    def get_route(self, route_id: str) -> dict:
        with self.db.read() as conn:
            row = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
        if row is None:
            raise EngineError(ROUTE_NOT_FOUND, f"Route not found: {route_id}", details=[{"route_id": route_id}])
        return _route_from_row(row)

    def update_route(self, route_id: str, data: Any, *, actor: str = "anonymous",
                     request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        if not isinstance(data, dict):
            raise EngineError(ROUTE_INVALID, "Route payload must be an object", details=[])
        with self.db.transaction() as conn:
            row = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
            if row is None:
                raise EngineError(ROUTE_NOT_FOUND, f"Route not found: {route_id}", details=[{"route_id": route_id}])
            current = dict(row._mapping)
            _check_revision(if_match, current.get("revision", 1), "route", route_id)
            existing = _route_from_row(row)
            existing_for_merge = {
                "name": existing["name"], "path": existing["path"], "http_method": existing["http_method"],
                "task_id": existing["task_id"], "task_version": existing["task_version"],
                "enabled": existing["enabled"], "config": existing["config"],
            }
            clean = self._validate_payload(data, existing=existing_for_merge)
            if "task_id" in data or "task_version" in data or "http_method" in data:
                self._check_task_binding(clean["task_id"], clean["task_version"], clean["http_method"])
            conflict = conn.execute(
                text("SELECT route_id FROM routes WHERE path=:p AND http_method=:m AND route_id != :rid"),
                {"p": clean["path"], "m": clean["http_method"], "rid": route_id},
            ).fetchone()
            if conflict is not None:
                raise EngineError(
                    ROUTE_CONFLICT,
                    f"Route already exists for {clean['http_method']} /webhooks/{clean['path']}",
                    details=[{"path": clean["path"], "http_method": clean["http_method"],
                              "existing_route_id": conflict._mapping["route_id"]}],
                )
            conn.execute(
                text(
                    "UPDATE routes SET name=:name, path=:path, http_method=:method, task_id=:tid,"
                    " task_version=:tver, enabled=:enabled, config_json=:cfg, updated_at=:now,"
                    " revision=revision+1, updated_by=:actor WHERE route_id=:rid"
                ),
                {"name": clean["name"], "path": clean["path"], "method": clean["http_method"],
                 "tid": clean["task_id"], "tver": clean["task_version"],
                 "enabled": 1 if clean["enabled"] else 0, "cfg": json_dumps(clean["config"]),
                 "now": now_ts(), "rid": route_id, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "ROUTE_UPDATE", "route", route_id)
            out = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
            return _route_from_row(out)

    def set_enabled(self, route_id: str, enabled: bool, *, actor: str = "anonymous",
                    request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_row(conn, route_id)
            _check_revision(if_match, row.get("revision", 1), "route", route_id)
            was_enabled = bool(int(row.get("enabled") or 0))
            if was_enabled == enabled:
                return _route_from_row(row)
            conn.execute(
                text("UPDATE routes SET enabled=:en, updated_at=:now, revision=revision+1, updated_by=:actor WHERE route_id=:rid"),
                {"en": 1 if enabled else 0, "now": now_ts(), "rid": route_id, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "ROUTE_ENABLE" if enabled else "ROUTE_DISABLE", "route", route_id)
            out = conn.execute(text("SELECT * FROM routes WHERE route_id=:rid"), {"rid": route_id}).fetchone()
            return _route_from_row(out)

    def delete_route(self, route_id: str, *, actor: str = "anonymous",
                     request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_row(conn, route_id)
            if if_match is not None:
                _check_revision(if_match, row.get("revision", 1), "route", route_id)
            conn.execute(text("DELETE FROM routes WHERE route_id=:rid"), {"rid": route_id})
            _record_audit(conn, actor, request_id, "ROUTE_DELETE", "route", route_id)
        return {"route_id": route_id, "deleted": True}

    # ------------------------------------------------------------------
    # webhook helpers
    # ------------------------------------------------------------------
    def match_route(self, http_method: str, route_path: str) -> dict:
        try:
            path = normalize_route_path(route_path)
        except EngineError:
            raise EngineError(ROUTE_NOT_FOUND, "Route not found", details=[{"path": route_path}])
        method = (http_method or "").upper()
        with self.db.read() as conn:
            row = conn.execute(
                text("SELECT * FROM routes WHERE path=:p AND http_method=:m AND enabled=1"),
                {"p": path, "m": method},
            ).fetchone()
        if row is None:
            raise EngineError(
                ROUTE_NOT_FOUND,
                f"Route not found or disabled for {method} /webhooks/{path}",
                details=[{"path": path, "http_method": method}],
            )
        return _route_from_row(row)

    @staticmethod
    def resolve_request_value(value: Any, request_ctx: dict) -> Any:
        if isinstance(value, str) and value.startswith("$request"):
            if value == "$request":
                return request_ctx
            if value.startswith("$request."):
                cur: Any = request_ctx
                for seg in value[len("$request."):].split("."):
                    if isinstance(cur, dict) and seg in cur:
                        cur = cur[seg]
                    else:
                        return None
                return cur
            return value
        if isinstance(value, dict):
            if len(value) == 1 and "$ref" in value and isinstance(value["$ref"], str):
                ref = value["$ref"]
                return RouteService.resolve_request_value(ref, request_ctx)
            if len(value) == 1 and "$request" in value and isinstance(value["$request"], str):
                suffix = value["$request"]
                return RouteService.resolve_request_value(
                    "$request" + (suffix if suffix.startswith(".") or suffix == "" else "." + suffix),
                    request_ctx,
                )
            return {k: RouteService.resolve_request_value(v, request_ctx) for k, v in value.items()}
        if isinstance(value, list):
            return [RouteService.resolve_request_value(v, request_ctx) for v in value]
        return value

    def build_webhook_input(self, route: dict, request_ctx: dict) -> dict:
        config = route.get("config") or {}
        mapping = config.get("input_mapping")
        if mapping is None:
            return {
                "body": request_ctx.get("body", {}),
                "query": request_ctx.get("query", {}),
                "headers": request_ctx.get("headers", {}),
                "path_params": request_ctx.get("path_params", {}),
                "method": request_ctx.get("method", "POST"),
                "path": request_ctx.get("path", ""),
                "route": {"route_id": route.get("route_id")},
            }
        resolved = self.resolve_request_value(mapping, request_ctx)
        if not isinstance(resolved, dict):
            raise EngineError(
                ROUTE_INVALID,
                "Route config.input_mapping must resolve to an object",
                details=[{"route_id": route.get("route_id")}],
            )
        return resolved
