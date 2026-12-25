"""Compatibility and negative contract checks for review 22 (G02, G19, A2)."""
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.errors import EngineError
from app.execution.interface import (
    CommitOutcome,
    ExecutionBackend,
    definition_uses_live_streams,
    require_stream_capability,
)
from app.runs.service import RunService
from app.storage.business import BusinessDataAccess
from app.bundle_plans import PlanCoordinator
from support import publish, simple_log_task

DECLARED = set(ExecutionBackend.__abstractmethods__)


class MinimalBackend(ExecutionBackend):
    """Substitute implementing only the declared ExecutionBackend methods."""

    def __init__(self):
        self.calls = []
        self.run = {
            "run_id": "run_min",
            "task_id": "subst",
            "task_version": "1.0.0",
            "status": "pending",
            "trigger_source": "api",
            "trigger_ref": None,
            "input": {},
            "output": None,
            "error": None,
            "created_at": 1.0,
            "started_at": None,
            "finished_at": None,
            "updated_at": 1.0,
        }

    def submit_run(self, submission):
        self.calls.append("submit_run")
        return {"run": dict(self.run), "duplicate": False, "idempotency": None}

    def claim_job(self, worker_id, lease_seconds):
        self.calls.append("claim_job")
        return None

    def renew_lease(self, job_id, worker_id, lease_version, lease_seconds):
        self.calls.append("renew_lease")
        return False

    def commit_leaf_success(self, job, worker_id, lease_version, output, *, skipped=False,
                            skipped_error=None):
        self.calls.append("commit_leaf_success")
        return CommitOutcome("committed", job.run_id, job.job_id, job.execution_id)

    def commit_leaf_failure(self, job, worker_id, lease_version, failure):
        self.calls.append("commit_leaf_failure")
        return CommitOutcome("committed", job.run_id, job.job_id, job.execution_id)

    def save_checkpoint(self, run_id, state):
        self.calls.append("save_checkpoint")
        return 1

    def recover_run(self, run_id):
        self.calls.append("recover_run")
        return dict(self.run)

    def cancel_run(self, run_id, *, audit=None):
        self.calls.append("cancel_run")
        self.run["status"] = "cancelled"
        return dict(self.run)

    def get_run_status(self, run_id):
        self.calls.append("get_run_status")
        return dict(self.run)

    def get_execution_state(self, run_id):
        self.calls.append("get_execution_state")
        return {"scopes": {}}

    def resume_run(self, run_id, *, allow_side_effect_retry=False, audit=None):
        self.calls.append("resume_run")
        self.run["status"] = "running"
        return dict(self.run)

    def commit_leaf_wait(self, job, worker_id, lease_version, wait_kind, wait_signal_name,
                         wait_deadline_at, event_data):
        self.calls.append("commit_leaf_wait")
        return CommitOutcome("committed", job.run_id, job.job_id, job.execution_id)

    def interrupt_execution(self, job, worker_id, lease_version, error_obj):
        self.calls.append("interrupt_execution")
        return CommitOutcome("committed", job.run_id, job.job_id, job.execution_id)

    def is_execution_cancelled(self, run_id, execution_id):
        self.calls.append("is_execution_cancelled")
        return False

    def deliver_signal(self, run_id, signal_name, signal_id, payload, payload_hash,
                       actor="system", request_id=None):
        self.calls.append("deliver_signal")
        return {"run_id": run_id, "signal_id": signal_id}

    def get_response(self, run_id):
        self.calls.append("get_response")
        return None

    def commit_default_timeout_response(self, run_id):
        self.calls.append("commit_default_timeout_response")
        return dict(self.run)

    def commit_custom_default_response(self, run_id, source, entry):
        self.calls.append("commit_custom_default_response")
        return dict(self.run)

    def node_test_slot(self):
        raise AssertionError("node_test_slot should not be used by RunService")

    def recover_due(self):
        self.calls.append("recover_due")
        return []

    def recover_all(self):
        self.calls.append("recover_all")
        return []

    def timeout_due_runs(self):
        self.calls.append("timeout_due_runs")
        return []


class DeclaredOnlySpy:
    """Fail on any attribute access outside the declared backend contract."""

    def __init__(self, target):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "accessed", set())

    def __getattr__(self, name):
        if name not in DECLARED:
            raise AssertionError(f"undeclared backend access: {name}")
        object.__getattribute__(self, "accessed").add(name)
        return getattr(object.__getattribute__(self, "_target"), name)


def test_minimal_backend_substitute_and_spy(api):
    client, engine = api.client, api.engine
    publish(client, simple_log_task("subst"))
    backend = MinimalBackend()
    spy = DeclaredOnlySpy(backend)
    service = RunService(engine.db, engine.settings, engine.registry, spy, engine.task_service)

    created = service.create_run_from_task("subst", "1.0.0", {})
    assert created["run"]["run_id"] == "run_min"
    assert service.get_run("run_min")["status"] == "pending"
    assert service.cancel_run("run_min")["status"] == "cancelled"
    assert service.resume_run("run_min", confirm_side_effect=True)["status"] == "running"
    assert service.get_execution_state("run_min") == {"scopes": {}}
    assert spy.accessed <= DECLARED
    assert backend.calls[:4] == ["submit_run", "get_run_status", "cancel_run", "resume_run"]


class QueryOnlyBusiness(BusinessDataAccess):
    def __init__(self):
        self.calls = []

    def query(self, sql, params=None):
        self.calls.append("query")
        return {"rows": [], "row_count": 0, "columns": []}

    def execute(self, sql, params=None):
        self.calls.append("execute")
        return {"row_count": 0, "last_insert_id": None}


def test_business_plan_requires_capability_before_touching_stores(engine):
    business = QueryOnlyBusiness()
    coordinator = PlanCoordinator(engine.bundle_service, business)
    options = coordinator.options(False, None)
    with pytest.raises(EngineError) as error:
        coordinator.preview("demo", "1.0.0", options, "actor")
    assert error.value.code == "BUSINESS_BUNDLE_UNSUPPORTED"
    assert error.value.http_status == 409
    assert business.calls == []
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM bundle_plans")) == 0
        assert conn.scalar(text("SELECT count(*) FROM bundle_operations")) == 0


def test_live_stream_requires_stream_capability(api):
    from support import upload_plugin

    client, engine = api.client, api.engine
    root = Path(__file__).resolve().parents[1] / "docs/examples/response-kit"
    assert upload_plugin(client, (root / "response_kit.zip").read_bytes()).status_code == 201
    assert client.post("/plugins/response_kit/versions/1.1.0/enable").status_code == 200
    import json

    publish(client, json.loads((root / "sse.json").read_text()))
    backend = MinimalBackend()
    service = RunService(engine.db, engine.settings, engine.registry, backend, engine.task_service)
    with pytest.raises(EngineError) as error:
        service.create_run_from_task("demo_sse", "1.1.0", {}, trigger_source="webhook")
    assert error.value.code == "STREAMING_UNSUPPORTED"
    assert error.value.http_status == 409
    assert backend.calls == []
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE task_id='demo_sse'")) == 0
    # The built-in backend satisfies the same capability check.
    require_stream_capability(engine.backend)


def test_live_stream_detection_ignores_ordinary_tasks():
    from app.task_engine.parser import parse_definition
    from support import simple_log_task as task

    assert not definition_uses_live_streams(parse_definition(task("plain")))
