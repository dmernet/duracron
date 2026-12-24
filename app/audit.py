"""Management audit trail (document 05 section 5.1).

Every mutating management request records exactly one ``management_audit`` row in
the same transaction as its mutation. Read-only requests and rejected/no-op
requests record nothing.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text

from app.core.errors import INVALID_REQUEST, EngineError
from app.core.utils import canonical_json, iso_to_ts, now_ts, ts_to_iso
from app.storage.database import DatabaseBackend

MAX_DETAIL_BYTES = 8192

# Complete audited-action registry for documents 05-18 (uppercase).
TASK_ACTIONS = {
    "TASK_CREATE", "TASK_UPDATE", "TASK_DELETE", "TASK_IMPORT", "TASK_PUBLISH",
    "TASK_DEPRECATE", "TASK_RUN", "TASK_TEST_RUN", "TASK_NODE_TEST",
}
RUN_ACTIONS = {"RUN_CANCEL", "RUN_RERUN", "RUN_RESUME", "RUN_SIGNAL"}
ROUTE_ACTIONS = {"ROUTE_CREATE", "ROUTE_UPDATE", "ROUTE_DELETE", "ROUTE_ENABLE", "ROUTE_DISABLE"}
SCHEDULE_ACTIONS = {
    "SCHEDULE_CREATE", "SCHEDULE_UPDATE", "SCHEDULE_DELETE", "SCHEDULE_ENABLE",
    "SCHEDULE_DISABLE", "SCHEDULE_RUN", "SCHEDULE_PAUSE_ALL", "SCHEDULE_RESUME_ALL",
}
PLUGIN_ACTIONS = {
    "PLUGIN_UPLOAD", "PLUGIN_ENABLE", "PLUGIN_DISABLE", "PLUGIN_UNINSTALL", "PLUGIN_DELETE", "BUNDLE_IMPORT",
}
OTHER_ACTIONS = {
    "SECRET_CREATE", "SECRET_UPDATE", "SECRET_DELETE", "SUBSCRIPTION_CREATE",
    "SUBSCRIPTION_UPDATE", "SUBSCRIPTION_DELETE", "QUEUE_PAUSE", "QUEUE_RESUME", "ARTIFACT_DELETE",
}
ALL_AUDIT_ACTIONS = TASK_ACTIONS | RUN_ACTIONS | ROUTE_ACTIONS | SCHEDULE_ACTIONS | PLUGIN_ACTIONS | OTHER_ACTIONS


def redact_detail(detail: Optional[dict]) -> Optional[str]:
    """Serialize an audit detail to compact JSON, truncating to the 8192-byte cap."""
    if detail is None:
        return None
    try:
        text_value = canonical_json(detail)
    except (TypeError, ValueError):
        text_value = '{"truncated": true}'
    encoded = text_value.encode("utf-8")
    if len(encoded) > MAX_DETAIL_BYTES:
        return '{"truncated": true}'
    return text_value


def record_audit(
    conn: Any,
    actor: str,
    request_id: Optional[str],
    action: str,
    resource_type: str,
    resource_id: Optional[str],
    resource_version: Optional[str] = None,
    detail: Optional[dict] = None,
) -> None:
    """Insert one audit row inside the caller's write transaction."""
    conn.execute(
        text(
            "INSERT INTO management_audit (actor, request_id, action, resource_type, resource_id,"
            " resource_version, outcome, detail_json, created_at)"
            " VALUES (:actor, :rid, :action, :rtype, :resid, :rver, 'success', :detail, :now)"
        ),
        {
            "actor": actor or "anonymous",
            "rid": request_id,
            "action": action,
            "rtype": resource_type,
            "resid": resource_id,
            "rver": resource_version,
            "detail": redact_detail(detail),
            "now": now_ts(),
        },
    )


def list_audit(
    db: DatabaseBackend,
    *,
    filters: dict,
    after_id: Optional[int] = None,
    limit: int = 50,
) -> dict:
    """Cursor-paginated audit listing, ordered by ascending audit_id."""
    where = []
    params: dict[str, Any] = {}
    if filters.get("actor"):
        where.append("actor = :actor")
        params["actor"] = filters["actor"]
    if filters.get("action"):
        where.append("action = :action")
        params["action"] = filters["action"]
    if filters.get("resource_type"):
        where.append("resource_type = :resource_type")
        params["resource_type"] = filters["resource_type"]
    if filters.get("resource_id"):
        where.append("resource_id = :resource_id")
        params["resource_id"] = filters["resource_id"]
    if filters.get("since"):
        ts = iso_to_ts(filters["since"])
        if ts is None:
            raise EngineError(INVALID_REQUEST, "Invalid 'since' timestamp",
                              details=[{"field": "since", "value": filters["since"]}])
        where.append("created_at >= :since")
        params["since"] = ts
    if filters.get("until"):
        ts = iso_to_ts(filters["until"])
        if ts is None:
            raise EngineError(INVALID_REQUEST, "Invalid 'until' timestamp",
                              details=[{"field": "until", "value": filters["until"]}])
        where.append("created_at <= :until")
        params["until"] = ts
    if after_id is not None:
        where.append("audit_id > :after_id")
        params["after_id"] = after_id
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with db.read() as conn:
        rows = conn.execute(
            text(
                f"SELECT * FROM management_audit{clause} ORDER BY audit_id ASC LIMIT :limit + 1"
            ),
            {**params, "limit": limit},
        ).fetchall()
    items = []
    for r in rows[:limit]:
        m = dict(r._mapping)
        detail = m.get("detail_json")
        parsed = None
        if detail:
            import json
            try:
                parsed = json.loads(detail)
            except (ValueError, TypeError):
                parsed = None
        items.append({
            "audit_id": m["audit_id"],
            "actor": m["actor"],
            "request_id": m.get("request_id"),
            "action": m["action"],
            "resource_type": m.get("resource_type"),
            "resource_id": m.get("resource_id"),
            "resource_version": m.get("resource_version"),
            "outcome": m.get("outcome"),
            "detail": parsed,
            "created_at": ts_to_iso(m.get("created_at")),
        })
    has_more = len(rows) > limit
    next_after_id = items[-1]["audit_id"] if items else None
    return {"items": items, "next_after_id": next_after_id, "has_more": has_more}
