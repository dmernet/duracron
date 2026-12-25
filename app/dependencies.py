"""Typed provider dependency projection over persisted rows and Run snapshots.

Legacy ``@fn:`` identifiers are decoded only in this module. Everything else
(kind, public identifier, callable version, provider type/ID/version) works with
the structured fields.
"""
from __future__ import annotations

from dataclasses import dataclass
import json

from sqlalchemy import text

from app.core.errors import EngineError, INVALID_STATE

FN_PREFIX = "@fn:"
ACTIVE_RUN_STATUSES = ("pending", "running", "waiting", "cancelling", "interrupted")


@dataclass(frozen=True)
class Dependency:
    kind: str
    identifier: str
    version: str
    provider_type: str
    provider_id: str
    provider_version: str

    def is_provider(self, provider_type: str, provider_id: str, provider_version: str) -> bool:
        return (
            self.provider_type == provider_type
            and self.provider_id == provider_id
            and self.provider_version == provider_version
        )


def split_method_id(method_id: str) -> tuple[str, str]:
    """Return ``(kind, public_identifier)`` from a stored dependency method_id."""
    if isinstance(method_id, str) and method_id.startswith(FN_PREFIX):
        return "function", method_id[len(FN_PREFIX):]
    return "method", method_id


def decode(
    method_id: str,
    method_version: str,
    provider_type: str = "",
    provider_id: str = "",
    provider_version: str = "",
) -> Dependency:
    kind, identifier = split_method_id(method_id)
    return Dependency(
        kind=kind,
        identifier=identifier,
        version=method_version,
        provider_type=provider_type or "",
        provider_id=provider_id or "",
        provider_version=provider_version or "",
    )


def from_row(row) -> Dependency:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    return decode(
        mapping["method_id"],
        mapping["method_version"],
        mapping.get("provider_type") or "",
        mapping.get("provider_id") or "",
        mapping.get("provider_version") or "",
    )


def _corrupt(run_id, reason: str) -> EngineError:
    details = [{"reason": reason}]
    if run_id is not None:
        details[0]["run_id"] = run_id
    return EngineError(INVALID_STATE, "Invalid dependency snapshot", details=details)


def _pin_from_dict(pin, section: str, run_id=None) -> Dependency:
    if not isinstance(pin, dict):
        raise _corrupt(run_id, "pin_not_object")
    if section == "methods":
        identifier = pin.get("method_id")
        version = pin.get("method_version") or pin.get("version")
        kind = "method"
    else:
        identifier = pin.get("function_id")
        version = pin.get("version")
        kind = "function"
    provider_type = pin.get("provider_type")
    provider_id = pin.get("provider_id")
    provider_version = pin.get("provider_version")
    if not all(isinstance(v, str) and v for v in (identifier, version, provider_type, provider_id, provider_version)):
        raise _corrupt(run_id, "pin_fields_missing")
    return Dependency(kind, identifier, version, provider_type, provider_id, provider_version)


def snapshot_dependencies(snapshot, run_id=None) -> list[Dependency]:
    """Validate one persisted Run snapshot and return its exact typed pins."""
    if not isinstance(snapshot, dict):
        raise _corrupt(run_id, "snapshot_not_object")
    pins: list[Dependency] = []
    for section in ("methods", "functions"):
        values = snapshot.get(section, [])
        if not isinstance(values, list):
            raise _corrupt(run_id, f"{section}_not_list")
        for pin in values:
            pins.append(_pin_from_dict(pin, section, run_id))
    return pins


def snapshot_pins(conn, run_id: str):
    raw = conn.execute(
        text("SELECT dependency_snapshot_json FROM runs WHERE run_id=:rid"), {"rid": run_id}
    ).scalar()
    if raw is None:
        return []
    try:
        snapshot = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise _corrupt(run_id, "snapshot_json_invalid") from exc
    return snapshot_dependencies(snapshot, run_id)


def active_provider_runs(
    conn,
    provider_type: str,
    provider_id: str,
    provider_version: str,
    *,
    statuses: tuple[str, ...] = ACTIVE_RUN_STATUSES,
) -> list[str]:
    """Return distinct active Run IDs pinning one exact provider version once."""
    placeholders = ",".join(f":s{i}" for i in range(len(statuses)))
    params = {f"s{i}": status for i, status in enumerate(statuses)}
    rows = conn.execute(
        text(f"SELECT run_id, dependency_snapshot_json FROM runs WHERE status IN ({placeholders})"),
        params,
    )
    active: list[str] = []
    seen: set[str] = set()
    for run_id, raw in rows:
        try:
            snapshot = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise _corrupt(run_id, "snapshot_json_invalid") from exc
        pins = snapshot_dependencies(snapshot, run_id)
        if any(pin.is_provider(provider_type, provider_id, provider_version) for pin in pins):
            if run_id not in seen:
                seen.add(run_id)
                active.append(run_id)
    return active


def task_dependency_rows(conn, task_version_id: str):
    rows = conn.execute(
        text("SELECT * FROM task_version_dependencies WHERE task_version_id=:id ORDER BY method_id, method_version"),
        {"id": task_version_id},
    ).fetchall()
    return [from_row(row) for row in rows]


def published_provider_task_refs(conn, provider_type: str, provider_id: str, provider_version: str):
    """Structured references from published/deprecated Task versions to one provider."""
    rows = conn.execute(
        text(
            "SELECT d.method_id, d.method_version, d.provider_type, d.provider_id, d.provider_version,"
            " tv.task_id, tv.version AS task_version, tv.status, tv.definition_hash"
            " FROM task_version_dependencies d JOIN task_versions tv ON tv.id = d.task_version_id"
            " WHERE d.provider_type=:ptype AND d.provider_id=:pid AND d.provider_version=:pver"
            " AND tv.status IN ('published','deprecated')"
            " ORDER BY tv.task_id, tv.version, d.method_id, d.method_version"
        ),
        {"ptype": provider_type, "pid": provider_id, "pver": provider_version},
    ).fetchall()
    refs = []
    for row in rows:
        mapping = row._mapping
        dependency = from_row(mapping)
        refs.append(
            {
                "dependency": dependency,
                "raw_method_id": mapping["method_id"],
                "method_id": mapping["method_id"],
                "method_version": mapping["method_version"],
                "task_id": mapping["task_id"],
                "task_version": mapping["task_version"],
                "status": mapping["status"],
                "definition_hash": mapping["definition_hash"],
            }
        )
    return refs
