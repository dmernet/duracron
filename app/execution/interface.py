"""Execution Backend interface and data contracts (spec/doc #2 section 5).

Task Engine / Run Manager talk to the Execution Backend only through this
interface. The built-in implementation (SQLite job queue + workers + leases +
checkpoints + recovery) is one adapter; a future Temporal-based adapter can
implement the same contract without touching Task definitions, Methods or
Plugins.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from app.task_engine.parser import TaskDefinition
from app.scheduler.occurrence import Occurrence


@dataclass
class RunSubmission:
    task_id: str
    task_version: str
    trigger_source: str  # api | webhook | schedule | subflow
    trigger_ref: Optional[str]
    input: dict
    definition: TaskDefinition
    definition_hash: str
    dependency_snapshot: dict
    run_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    subflow_depth: int = 0
    idempotency_scope: Optional[str] = None
    idempotency_key: Optional[str] = None
    request_hash: Optional[str] = None
    enforce_concurrency_limit: bool = True
    task_max_concurrent_runs: Optional[int] = None
    run_kind: str = "production"
    triggered_by: str = "anonymous"
    rerun_of: Optional[str] = None
    draft_revision: Optional[int] = None
    occurrence: Optional[Occurrence] = None
    audit: Optional[tuple[str, Optional[str], str]] = None


@dataclass
class ClaimedJob:
    job_id: str
    run_id: str
    node_id: str
    node_type: str
    execution_id: str
    attempts: int
    max_attempts: int
    lease_version: int
    requeued_reason: Optional[str]
    input: dict
    node_config: dict
    run: dict
    definition: TaskDefinition
    dependency_snapshot: dict
    secret_refs: tuple[tuple[str, int], ...] = ()
    worker_id: Optional[str] = None


@dataclass
class FailureInfo:
    status: str  # business_error | execution_error | timeout | cancelled | interrupted
    error: dict
    retry_on: list = field(default_factory=lambda: ["execution_error", "timeout"])
    side_effect: bool = False
    idempotency: str = "none"
    client_key_present: bool = True
    allow_retry: bool = True
    delay_seconds: float = 0.0


@dataclass
class CommitOutcome:
    status: str  # committed | retry_scheduled | lease_lost | frozen
    run_id: str
    job_id: str
    execution_id: str
    node_status: Optional[str] = None
    run_status: Optional[str] = None
    response_committed: bool = False
    error: Optional[dict] = None
    retry_delay: Optional[float] = None
    detail: Optional[str] = None


class ExecutionBackend(ABC):
    """Unified durable-execution contract.

    All parameters are plain data objects (no DB connections / sessions leak to
    callers). Implementations must guarantee the following commit semantics:
    node result + checkpoint + follow-up jobs + run state + response commit are
    committed in one atomic unit guarded by the job lease & fencing token.
    """

    @abstractmethod
    def submit_run(self, submission: RunSubmission) -> dict:
        """Persistently create a Run, initial checkpoint and first jobs.

        Returns ``{"run": <run dict>, "duplicate": bool, "idempotency": dict|None}``.
        """

    @abstractmethod
    def claim_job(self, worker_id: str, lease_seconds: float) -> Optional[ClaimedJob]:
        """Atomically claim one due pending job, incrementing the fencing token."""

    @abstractmethod
    def renew_lease(self, job_id: str, worker_id: str, lease_version: int, lease_seconds: float) -> bool:
        """Extend the lease of a running job. False means the lease was lost."""

    @abstractmethod
    def commit_leaf_success(self, job: ClaimedJob, worker_id: str, lease_version: int, output: Any, *,
                            skipped: bool = False, skipped_error: Optional[dict] = None) -> CommitOutcome:
        """Commit a successful (or skipped) leaf node execution and advance the flow."""

    @abstractmethod
    def commit_leaf_failure(self, job: ClaimedJob, worker_id: str, lease_version: int, failure: FailureInfo) -> CommitOutcome:
        """Commit a failed leaf node execution; schedules a retry when policy allows."""

    @abstractmethod
    def save_checkpoint(self, run_id: str, state: dict) -> int:
        """Persist an explicit checkpoint of the execution state."""

    @abstractmethod
    def recover_run(self, run_id: str) -> dict:
        """Run recovery checks for one Run (subflows, frozen providers, stuck state)."""

    @abstractmethod
    def cancel_run(self, run_id: str, *, audit=None) -> dict:
        """Cooperatives cancellation of a Run and its active child Runs."""

    @abstractmethod
    def get_run_status(self, run_id: str) -> dict:
        """Return the run status view."""

    @abstractmethod
    def get_execution_state(self, run_id: str) -> dict:
        """Return the latest checkpoint ExecutionState."""

    @abstractmethod
    def resume_run(self, run_id: str, *, allow_side_effect_retry: bool = False, audit=None) -> dict:
        """Requeue unfinished work of an interrupted Run."""

    @abstractmethod
    def commit_leaf_wait(self, job: ClaimedJob, worker_id: str, lease_version: int,
                         wait_kind: str, wait_signal_name: Optional[str],
                         wait_deadline_at: Optional[float], event_data: Optional[dict]) -> CommitOutcome:
        """Commit a durable suspension (wait/signal) for a leaf attempt."""

    @abstractmethod
    def interrupt_execution(self, job: ClaimedJob, worker_id: str, lease_version: int,
                            error_obj: dict) -> CommitOutcome:
        """Mark an unconfirmed side-effecting attempt as interrupted."""

    @abstractmethod
    def is_execution_cancelled(self, run_id: str, execution_id: str) -> bool:
        """Report whether a running attempt should stop cooperatively."""

    @abstractmethod
    def deliver_signal(self, run_id: str, signal_name: str, signal_id: str, payload: dict,
                       payload_hash: str, actor: str = "system",
                       request_id: Optional[str] = None) -> dict:
        """Deliver an external signal to a waiting Run."""

    @abstractmethod
    def get_response(self, run_id: str) -> Optional[dict]:
        """Return the committed HTTP response descriptor for a Run, if any."""

    @abstractmethod
    def commit_default_timeout_response(self, run_id: str) -> dict:
        """Commit the configured default timeout response when none was sent."""

    @abstractmethod
    def commit_custom_default_response(self, run_id: str, source: str, entry: dict) -> dict:
        """Commit a route-specific default response descriptor."""

    @abstractmethod
    def node_test_slot(self):
        """Context manager reserving one synchronous node-test slot."""

    @abstractmethod
    def recover_due(self) -> list:
        """Run one bounded periodic recovery pass."""

    @abstractmethod
    def recover_all(self) -> list:
        """Recover every active Run (startup pass)."""

    @abstractmethod
    def timeout_due_runs(self) -> list:
        """Fail active Runs whose run deadline has elapsed."""


class StreamCapability(Protocol):
    """Optional live HTTP delivery adapter, built-in only.

    Implementations must provide attach, release, replay and expiry together.
    Ordinary durable execution never dereferences this capability.
    """

    def open(self, conn: Any, run: dict, out: dict, now: float) -> Any: ...

    def finish(self, conn: Any, run_id: str, state: str, now: float, code: Optional[str] = None) -> None: ...

    def metadata(self, stream_id: str) -> dict: ...

    async def attach(self, engine: Any, stream_id: str, token: Optional[str] = None,
                     cursor: Optional[int] = None) -> Any: ...

    def sweep(self, interrupt: bool = False) -> int: ...

    async def drain(self) -> None: ...


STREAM_METHODS = ("open", "finish", "sweep", "drain", "attach", "metadata")


def require_stream_capability(backend: Any) -> None:
    """Reject live HTTP admission before creating a Run when the adapter lacks streams."""
    from app.core.errors import EngineError

    streams = getattr(backend, "streams", None)
    if streams is None or not all(callable(getattr(streams, name, None)) for name in STREAM_METHODS):
        raise EngineError(
            "STREAMING_UNSUPPORTED",
            "Execution backend does not provide live HTTP stream delivery",
            http_status=409,
        )


def definition_uses_live_streams(definition: TaskDefinition) -> bool:
    for node in definition.nodes.values():
        if node.get("node_type") == "response":
            if (node.get("config") or {}).get("body_mode") in ("stream", "sse"):
                return True
    return False
