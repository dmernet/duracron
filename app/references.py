"""Reference scanning for ``$secret`` and ``$artifact`` objects (documents 06/07).

These helpers walk a JSON structure and report every ``$secret`` / ``$artifact``
reference with its location path and validity. Callers decide whether a location
is allowed or forbidden and whether the referenced secret/artifact exists.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

SECRET_NAME_RE = re.compile(r"^[a-zA-Z_][A-Za-z0-9_.-]{0,127}$")
ARTIFACT_ID_RE = re.compile(r"^art_[0-9a-f]{32}$")


def is_valid_secret_name(name: Any) -> bool:
    return isinstance(name, str) and bool(SECRET_NAME_RE.match(name))


def is_valid_artifact_id(artifact_id: Any) -> bool:
    return isinstance(artifact_id, str) and bool(ARTIFACT_ID_RE.match(artifact_id))


def walk_references(
    obj: Any,
    on_secret: Callable[[list, Any, bool], None],
    on_artifact: Callable[[list, Any, bool], None],
    path: Optional[list] = None,
) -> None:
    """Recursively walk ``obj``, reporting secret/artifact reference objects.

    A reference object is any dict containing the ``$secret`` or ``$artifact``
    key. It is valid only when it is a single-key object whose value is a
    well-formed name/id; otherwise the ``valid`` flag passed to the callback is
    ``False``. Reference objects are not recursed into.
    """
    path = path if path is not None else []
    if isinstance(obj, dict):
        has_secret = "$secret" in obj
        has_artifact = "$artifact" in obj
        if has_secret or has_artifact:
            if has_secret:
                valid = len(obj) == 1 and is_valid_secret_name(obj["$secret"])
                on_secret(path, obj["$secret"], valid)
            if has_artifact:
                valid = len(obj) == 1 and is_valid_artifact_id(obj["$artifact"])
                on_artifact(path, obj["$artifact"], valid)
            return
        for k, v in obj.items():
            walk_references(v, on_secret, on_artifact, path + [k])
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            walk_references(v, on_secret, on_artifact, path + [i])


def collect_secret_names(obj: Any) -> list[str]:
    names: list[str] = []
    walk_references(
        obj,
        on_secret=lambda _p, name, valid: names.append(name) if valid and isinstance(name, str) else None,
        on_artifact=lambda _p, _a, _v: None,
    )
    return names


def collect_artifact_ids(obj: Any) -> list[str]:
    ids: list[str] = []
    walk_references(
        obj,
        on_secret=lambda _p, _n, _v: None,
        on_artifact=lambda _p, aid, valid: ids.append(aid) if valid and isinstance(aid, str) else None,
    )
    return ids


def has_secret_reference(obj: Any) -> bool:
    found = False

    def _on_secret(_p, _n, _v):
        nonlocal found
        found = True

    walk_references(obj, on_secret=_on_secret, on_artifact=lambda _p, _a, _v: None)
    return found


def has_artifact_reference(obj: Any) -> bool:
    found = False

    def _on_artifact(_p, _a, _v):
        nonlocal found
        found = True

    walk_references(obj, on_secret=lambda _p, _n, _v: None, on_artifact=_on_artifact)
    return found


# ---------------------------------------------------------------------------
# Task / Route / Schedule reference validation
# ---------------------------------------------------------------------------
def _forbidden_finding(nid: Optional[str], field: str, code: str, ref_kind: str) -> dict:
    return {
        "node_id": nid, "field": field, "code": code,
        "message": f"${ref_kind} reference is not allowed here",
    }


def _invalid_finding(nid: Optional[str], field: str, code: str, ref_kind: str) -> dict:
    return {
        "node_id": nid, "field": field, "code": code,
        "message": f"Malformed ${ref_kind} reference",
    }


def _scan_secret_allowed(val: Any, nid: Optional[str], field: str, findings: list,
                         secret_exists: Optional[Callable[[str], bool]], require_exist: bool) -> None:
    def on_secret(path, name, valid):
        f = field + "." + ".".join(str(p) for p in path) if path else field
        if not valid:
            findings.append(_invalid_finding(nid, f, "SECRET_REF_INVALID", "secret"))
            return
        if require_exist and secret_exists is not None and not secret_exists(name):
            findings.append({
                "node_id": nid, "field": f, "code": "SECRET_NOT_FOUND",
                "message": f"Secret not found: {name}",
            })

    walk_references(val, on_secret=on_secret, on_artifact=lambda _p, _a, _v: None)


def _scan_artifact_allowed(val: Any, nid: Optional[str], field: str, findings: list,
                           artifact_exists: Optional[Callable[[str], bool]], require_exist: bool) -> None:
    def on_artifact(path, aid, valid):
        f = field + "." + ".".join(str(p) for p in path) if path else field
        if not valid:
            findings.append(_invalid_finding(nid, f, "ARTIFACT_REF_INVALID", "artifact"))
            return
        if require_exist and artifact_exists is not None and not artifact_exists(aid):
            findings.append({
                "node_id": nid, "field": f, "code": "ARTIFACT_NOT_FOUND",
                "message": f"Artifact not found: {aid}",
            })

    walk_references(val, on_secret=lambda _p, _n, _v: None, on_artifact=on_artifact)


def _scan_secret_forbidden(val: Any, nid: Optional[str], field: str, findings: list) -> None:
    def on_secret(path, _name, _valid):
        f = field + "." + ".".join(str(p) for p in path) if path else field
        findings.append(_forbidden_finding(nid, f, "SECRET_REF_FORBIDDEN", "secret"))

    walk_references(val, on_secret=on_secret, on_artifact=lambda _p, _a, _v: None)


def _scan_artifact_forbidden(val: Any, nid: Optional[str], field: str, findings: list) -> None:
    def on_artifact(path, _aid, _valid):
        f = field + "." + ".".join(str(p) for p in path) if path else field
        findings.append(_forbidden_finding(nid, f, "ARTIFACT_REF_FORBIDDEN", "artifact"))

    walk_references(val, on_secret=lambda _p, _n, _v: None, on_artifact=on_artifact)


def validate_task_secret_refs(
    definition: Any,
    secret_exists: Optional[Callable[[str], bool]] = None,
    require_exist: bool = False,
) -> list[dict]:
    findings: list[dict] = []
    if not isinstance(definition, dict):
        return findings
    nodes = definition.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            nid = node.get("node_id")
            config = node.get("config") if isinstance(node.get("config"), dict) else {}
            if node.get("node_type") == "method":
                for key, val in config.items():
                    if key == "inputs":
                        _scan_secret_allowed(val, nid, "config.inputs", findings, secret_exists, require_exist)
                    else:
                        _scan_secret_forbidden(val, nid, f"config.{key}", findings)
            else:
                _scan_secret_forbidden(config, nid, "config", findings)
    for key, val in definition.items():
        if key in ("nodes", "edges"):
            continue
        _scan_secret_forbidden(val, None, key, findings)
    return findings


def validate_task_artifact_refs(
    definition: Any,
    artifact_exists: Optional[Callable[[str], bool]] = None,
    require_exist: bool = False,
) -> list[dict]:
    findings: list[dict] = []
    if not isinstance(definition, dict):
        return findings
    nodes = definition.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            nid = node.get("node_id")
            config = node.get("config") if isinstance(node.get("config"), dict) else {}
            if node.get("node_type") == "method":
                for key, val in config.items():
                    if key == "inputs":
                        _scan_artifact_allowed(val, nid, "config.inputs", findings, artifact_exists, require_exist)
                    else:
                        _scan_artifact_forbidden(val, nid, f"config.{key}", findings)
            else:
                _scan_artifact_forbidden(config, nid, "config", findings)
    for key, val in definition.items():
        if key in ("nodes", "edges"):
            continue
        _scan_artifact_forbidden(val, None, key, findings)
    return findings


def forbidden_secret_findings(obj: Any, field: str = "config") -> list[dict]:
    findings: list[dict] = []
    _scan_secret_forbidden(obj, None, field, findings)
    return findings


def forbidden_artifact_findings(obj: Any, field: str = "config") -> list[dict]:
    findings: list[dict] = []
    _scan_artifact_forbidden(obj, None, field, findings)
    return findings
