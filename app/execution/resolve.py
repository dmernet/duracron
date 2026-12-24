"""Input reference resolution and secret redaction (documents 06/07).

Resolution happens only at method-call execution time, immediately before input
schema validation. Resolved secret values live only in worker memory and the
per-execution redaction set; they are never written back to persisted inputs.
"""
from __future__ import annotations

from typing import Any, Optional

from app.methods.base import MethodBusinessError


def resolve_method_inputs(
    inputs: Any,
    secret_service: Any = None,
    artifact_service: Any = None,
) -> tuple[Any, set, list]:
    """Resolve ``$secret`` / ``$artifact`` references in a method input value.

    Returns ``(resolved_inputs, redaction_set, secret_refs)``.
    """
    redaction: set = set()
    secret_refs: list = []

    def _resolve(obj: Any) -> Any:
        if isinstance(obj, dict):
            if len(obj) == 1 and "$secret" in obj:
                name = obj["$secret"]
                if secret_service is None:
                    raise MethodBusinessError("SECRET_NOT_FOUND", f"Secret not found: {name}")
                value, revision = secret_service.resolve(name)
                redaction.add(value)
                secret_refs.append({"name": name, "revision": revision})
                return value
            if len(obj) == 1 and "$artifact" in obj:
                artifact_id = obj["$artifact"]
                if artifact_service is None:
                    raise MethodBusinessError("ARTIFACT_NOT_FOUND", f"Artifact not found: {artifact_id}")
                return artifact_service.resolve_artifact_reference(artifact_id)
            return {k: _resolve(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_resolve(v) for v in obj]
        return obj

    resolved = _resolve(inputs)
    return resolved, redaction, secret_refs


def redact_value(value: Any, redaction: set) -> Any:
    """Replace every exact occurrence of each redaction value with ``***``.

    Longer values are replaced first (document 06 section 6.2).
    """
    if not redaction:
        return value
    ordered = sorted((str(v) for v in redaction), key=len, reverse=True)

    def _redact(obj: Any) -> Any:
        if isinstance(obj, str):
            for token in ordered:
                if token:
                    obj = obj.replace(token, "***")
            return obj
        if isinstance(obj, dict):
            return {k: _redact(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_redact(v) for v in obj]
        return obj

    return _redact(value)
