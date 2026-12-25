"""Method contract (spec section 7.1) and shared runtime types."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from app.core.logging import get_logger, kv

_method_logger = get_logger("run")


class MethodBusinessError(Exception):
    """Business rule rejection — never retried automatically."""

    def __init__(self, code: str = "BUSINESS_ERROR", message: str = "business rule rejected", details: Optional[list] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []


class MethodExecutionError(Exception):
    """Execution failure (third-party unavailable, internal error, ...)."""

    def __init__(self, code: str = "METHOD_EXECUTION_ERROR", message: str = "method execution failed", details: Optional[list] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []


@dataclass
class MethodResult:
    status: str = "success"  # success | business_error | execution_error | timeout | cancelled
    output: Any = None
    error: Optional[dict] = None

    @classmethod
    def success(cls, output: Any = None) -> "MethodResult":
        return cls(status="success", output=output if output is not None else {}, error=None)

    @classmethod
    def business_error(cls, code: str = "BUSINESS_ERROR", message: str = "business rule rejected", details: Optional[list] = None) -> "MethodResult":
        return cls(status="business_error", output=None, error={"code": code, "message": message, "details": details or []})

    @classmethod
    def execution_error(cls, code: str = "METHOD_EXECUTION_ERROR", message: str = "method execution failed", details: Optional[list] = None) -> "MethodResult":
        return cls(status="execution_error", output=None, error={"code": code, "message": message, "details": details or []})

    @classmethod
    def timeout(cls, message: str = "method execution timed out", details: Optional[list] = None) -> "MethodResult":
        return cls(status="timeout", output=None, error={"code": "METHOD_TIMEOUT", "message": message, "details": details or []})

    @classmethod
    def cancelled(cls, message: str = "method execution cancelled") -> "MethodResult":
        return cls(status="cancelled", output=None, error={"code": "METHOD_CANCELLED", "message": message, "details": []})


@dataclass
class MethodContext:
    """Execution context handed to every Method / plugin.

    It is a controlled Host API: plugins can read identity metadata, emit run
    logs, observe cooperative cancellation, and read the execution-scoped
    idempotency key. They never receive database connections or ORM sessions.
    """

    run_id: str
    node_id: str
    execution_id: str
    attempt: int = 1
    task_id: str = ""
    task_version: str = ""
    trigger_source: str = ""
    parent_run_id: Optional[str] = None
    idempotency_key: str = ""
    timeout: Optional[float] = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _started_at: float = field(default_factory=time.time)

    # Host API hooks injected by the engine (documents 06/07/08).
    open_artifact_reader: Any = None
    stage_artifact: Any = None
    stream: Any = None
    assets: Any = None
    asset_settings: Any = None
    secret_resolver: Optional[Callable[[str], tuple[str, int]]] = None
    artifact_reader: Optional[Callable[[str], bytes]] = None
    artifact_storer: Optional[Callable[..., dict]] = None
    node_log_sink: Optional[Callable[[str, str, set], None]] = None
    # Redaction set of resolved secret values + used secret refs (name, revision).
    redaction: set = field(default_factory=set)
    secret_refs: list = field(default_factory=list)

    node_test_request_id: Optional[str] = None
    work_scope: Any = None

    # --- cooperative cancellation ------------------------------------------
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise MethodCancelled()

    async def sleep(self, seconds: float, *, step: float = 0.05) -> None:
        """Async sleep that wakes up early when cancelled."""
        import asyncio

        remaining = max(0.0, float(seconds))
        while remaining > 0:
            if self.cancel_event.is_set():
                raise MethodCancelled()
            chunk = min(step, remaining)
            await asyncio.sleep(chunk)
            remaining -= chunk

    # --- host API ------------------------------------------------------------
    def log(self, message: str, *, level: str = "info", **data: Any) -> None:
        if self.redaction:
            from app.execution.resolve import redact_value
            message = redact_value(message, self.redaction)
            data = redact_value(data, self.redaction)
        lvl = getattr(_method_logger, str(level).lower(), _method_logger.info) if isinstance(level, str) else _method_logger.info
        if not callable(lvl):
            lvl = _method_logger.info
        lvl("%s %s", message, kv({
            "run_id": self.run_id, "task_id": self.task_id, "node_id": self.node_id,
            "execution_id": self.execution_id, "attempt": self.attempt, "data": data or None,
        }))
        if self.node_log_sink is not None:
            try:
                self.node_log_sink(str(level).lower(), message, self.redaction)
            except Exception:  # noqa: BLE001 - logs are best-effort
                pass

    def get_secret(self, name: str) -> str:
        """Resolve a secret by name (document 06 section 6.3)."""
        if self.secret_resolver is None:
            raise MethodBusinessError("SECRET_NOT_FOUND", f"Secret not found: {name}")
        try:
            value, revision = self.secret_resolver(name)
        except Exception:
            raise MethodBusinessError("SECRET_NOT_FOUND", f"Secret not found: {name}")
        self.redaction.add(value)
        self.secret_refs.append({"name": name, "revision": revision})
        return value

    def read_artifact(self, artifact_id: str) -> bytes:
        """Read artifact content (document 07 section 6.2)."""
        if self.artifact_reader is None:
            raise MethodBusinessError("ARTIFACT_NOT_FOUND", f"Artifact not found: {artifact_id}")
        return self.artifact_reader(artifact_id)

    def store_artifact(self, name: str, data: bytes, content_type: str = "application/octet-stream") -> dict:
        """Store artifact content (document 07 section 6.2)."""
        if self.artifact_storer is None:
            raise MethodBusinessError("ARTIFACT_INVALID", "Artifact storage is unavailable")
        return self.artifact_storer(name, data, content_type)

    @property
    def host(self) -> "MethodContext":
        return self

    def elapsed(self) -> float:
        return time.time() - self._started_at


class MethodCancelled(Exception):
    """Raised by cooperative methods when cancellation is observed."""


class MethodTimeoutError(Exception):
    """Raised by a method (or the engine timeout guard) when execution timed out."""


class MethodSuspension(Exception):
    """Engine-internal suspension directive from a built-in wait method (document 14).

    Instructs the worker to commit a node ``waiting`` transition instead of a
    normal success/failure result. Not part of the public plugin contract.
    """

    def __init__(self, wait_kind: str, *, wait_signal_name: Optional[str] = None,
                 wait_deadline_at: Optional[float] = None, event_data: Optional[dict] = None) -> None:
        super().__init__("method suspension")
        self.wait_kind = wait_kind
        self.wait_signal_name = wait_signal_name
        self.wait_deadline_at = wait_deadline_at
        self.event_data = event_data


class BaseMethod:
    method_id: str = ""
    version: str = "1.0.0"
    name: str = ""
    description: str = ""
    input_schema: dict = {}
    output_schema: dict = {}
    timeout: float = 30.0
    retry_policy: dict = {"max_attempts": 1, "delay_seconds": 0}
    idempotency: str = "none"  # none | client_key | execution_id
    side_effect: bool = False
    registration_status: str = "available"  # available | disabled

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        raise NotImplementedError

    def metadata(self) -> dict:
        return {
            "method_id": self.method_id,
            "version": self.version,
            "name": self.name or self.method_id,
            "description": self.description,
            "input_schema": self.input_schema or {},
            "output_schema": self.output_schema or {},
            "timeout": float(self.timeout or 30.0),
            "retry_policy": dict(self.retry_policy or {"max_attempts": 1, "delay_seconds": 0}),
            "idempotency": self.idempotency or "none",
            "side_effect": bool(self.side_effect),
        }


def normalize_method_output(result: Any) -> MethodResult:
    """Convert a raw method return value into a MethodResult."""
    if isinstance(result, MethodResult):
        return result
    if isinstance(result, dict) and "__duracron_result__" in result:
        return MethodResult(
            status=result.get("status", "success"),
            output=result.get("output"),
            error=result.get("error"),
        )
    return MethodResult.success(result if result is not None else {})
