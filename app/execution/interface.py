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
from typing import Any, Optional

from app.task_engine.parser import TaskDefinition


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
    def cancel_run(self, run_id: str) -> dict:
        """Cooperatives cancellation of a Run and its active child Runs."""

    @abstractmethod
    def get_run_status(self, run_id: str) -> dict:
        """Return the run status view."""

    @abstractmethod
    def get_execution_state(self, run_id: str) -> dict:
        """Return the latest checkpoint ExecutionState."""
