"""Execution backend, lease/fencing, retry, recovery, timeout & resume tests (spec 4, 5, 10)."""
from __future__ import annotations

import copy
import time

from sqlalchemy import text

from support import (
    TESTKIT_MANIFEST,
    edge,
    end_node,
    kit_files,
    kit_zip,
    log_node,
    method_node,
    poll_run,
    publish,
    run_nodes,
    simple_log_task,
    start_node,
    start_run,
    wait_until,
    zip_bytes,
)


# ---------------------------------------------------------------------------
# direct-engine helpers (no worker pool / scheduler / recovery loops running)
# ---------------------------------------------------------------------------
def _new_engine(settings_factory, **overrides):
    from app.engine import Engine
    return Engine(settings_factory(**overrides))


def _method_task(task_id: str, method_id: str, inputs: dict, *, retry: dict | None = None,
                 trigger_types: list | None = None, settings: dict | None = None) -> dict:
    cfg: dict = {"method_id": method_id, "method_version": "1.0.0", "inputs": inputs}
    if retry is not None:
        cfg["retry"] = retry
    task = {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": trigger_types or ["api"],
        "nodes": [
            start_node(),
            {"node_id": "call", "node_type": "method", "config": cfg},
            end_node(output_mapping={"result": {"$ref": "nodes.call.output"}}),
        ],
        "edges": [edge("start", "call"), edge("call", "end")],
    }
    if settings is not None:
        task["settings"] = settings
    return task


def _submit(engine, task: dict, input_data: dict | None = None, **kw) -> str:
    engine.task_service.create_task(task)
    engine.task_service.publish(task["task_id"], task["version"])
    res = engine.run_service.create_run_from_task(task["task_id"], task["version"], input_data or {}, **kw)
    return res["run"]["run_id"]


def _events(engine, run_id: str) -> list[str]:
    return [e["event_type"] for e in engine.run_service.list_run_events(run_id, page_size=300)["items"]]


def _job_row(engine, job_id: str) -> dict:
    with engine.db.read() as conn:
        row = conn.execute(text("SELECT * FROM execution_jobs WHERE job_id=:jid"), {"jid": job_id}).fetchone()
    return dict(row._mapping)


def _nodes(engine, run_id: str) -> dict[str, dict]:
    items = engine.run_service.list_run_nodes(run_id, page_size=300)["items"]
    return {n["node_id"]: n for n in items}


# ---------------------------------------------------------------------------
# Lease / fencing / duplicate commits
# ---------------------------------------------------------------------------
def test_lease_expiry_requeues_job_and_rejects_stale_fencing_token(settings_factory):
    engine = _new_engine(settings_factory)
    try:
        task = simple_log_task("lease_task")
        rid = _submit(engine, task)
        job1 = engine.backend.claim_job("worker-A", 0.25)
        assert job1 is not None and job1.node_id == "log1"
        old_lv = job1.lease_version
        old_attempt = job1.attempts
        assert old_lv == 1 and old_attempt == 1
        # renew with wrong worker or stale fencing token fails
        assert engine.backend.renew_lease(job1.job_id, "worker-B", old_lv, 5.0) is False
        assert engine.backend.renew_lease(job1.job_id, "worker-A", old_lv + 99, 5.0) is False
        # no second claim while lease valid
        assert engine.backend.claim_job("worker-B", 1.0) is None

        time.sleep(0.32)
        recovered = engine.backend.recover_run(rid)
        assert recovered["status"] == "running"
        ev = _events(engine, rid)
        assert "JOB_LEASE_EXPIRED" in ev and "JOB_REQUEUED" in ev and "RUN_RECOVERED" in ev
        job_row = _job_row(engine, job1.job_id)
        assert job_row["status"] == "pending" and job_row["lease_version"] == old_lv + 1
        assert engine.run_service.list_run_nodes(rid, page_size=10)["items"][1]["status"] == "pending"

        # stale worker tries to commit success and failure with the old fencing token
        stale_ok = engine.backend.commit_leaf_success(job1, "worker-A", old_lv, {"logged": True})
        assert stale_ok.status == "lease_lost"
        assert stale_ok.error["code"] == "JOB_LEASE_LOST"
        stale_fail = engine.backend.commit_leaf_failure(
            job1, "worker-A", old_lv,
            __import__("app.execution.interface", fromlist=["FailureInfo"]).FailureInfo(
                status="execution_error", error={"code": "X", "message": "x", "details": []}),
        )
        assert stale_fail.status == "lease_lost" and stale_fail.error["code"] == "JOB_LEASE_LOST"
        assert engine.backend.get_run_status(rid)["status"] == "running"

        job2 = engine.backend.claim_job("worker-B", 5.0)
        assert job2 is not None and job2.job_id == job1.job_id
        assert job2.lease_version == old_lv + 2 and job2.attempts == old_attempt + 1
        out = {"logged": True, "message": "hello", "level": "info"}
        res = engine.backend.commit_leaf_success(job2, "worker-B", job2.lease_version, out)
        assert res.status == "committed" and res.node_status == "success" and res.run_status == "success"
        run = engine.backend.get_run_status(rid)
        assert run["status"] == "success" and run["output"] == out
        ev = _events(engine, rid)
        assert ev.count("NODE_EXECUTION_SUCCEEDED") == 1 and "RUN_SUCCEEDED" in ev
        node = _nodes(engine, rid)["log1"]
        assert node["status"] == "success" and node["attempt"] == 2

        # idempotent duplicate success commit (same output) is accepted
        dup = engine.backend.commit_leaf_success(job2, "worker-B", job2.lease_version, out)
        assert dup.status == "committed" and dup.detail == "duplicate" and dup.run_status == "success"
        # different output for an already terminal job -> NODE_EXECUTION_CONFLICT
        try:
            engine.backend.commit_leaf_success(job2, "worker-B", job2.lease_version, {"other": 1})
            raise AssertionError("expected conflict")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "NODE_EXECUTION_CONFLICT"
        try:
            engine.backend.commit_leaf_failure(
                job2, "worker-B", job2.lease_version,
                __import__("app.execution.interface", fromlist=["FailureInfo"]).FailureInfo(
                    status="execution_error", error={"code": "X", "message": "x", "details": []}),
            )
            raise AssertionError("expected conflict")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "NODE_EXECUTION_CONFLICT"
    finally:
        engine.db.dispose()


# ---------------------------------------------------------------------------
# Retry policies
# ---------------------------------------------------------------------------
def test_execution_error_retry_with_delay_and_exhaustion(settings_factory):
    from app.execution.interface import FailureInfo

    engine = _new_engine(settings_factory)
    try:
        engine.plugin_manager.upload_plugin(kit_zip())
        engine.plugin_manager.enable_plugin("testkit", "1.0.0")

        task = _method_task("retry_task", "testkit.flaky", {"fail_times": 1, "key": "k"},
                            retry={"max_attempts": 2, "delay_seconds": 0.15})
        rid = _submit(engine, task)
        job1 = engine.backend.claim_job("w1", 5.0)
        assert job1 is not None
        err = {"code": "TESTKIT_FAIL", "message": "execution failure on attempt 1", "details": []}
        out = engine.backend.commit_leaf_failure(job1, "w1", job1.lease_version, FailureInfo(
            status="execution_error", error=err, retry_on=["execution_error", "timeout"],
            side_effect=False, idempotency="none", allow_retry=True, delay_seconds=0.15,
        ))
        assert out.status == "retry_scheduled" and out.node_status == "pending"
        assert out.retry_delay == 0.15 and out.run_status == "running"
        row = _job_row(engine, job1.job_id)
        assert row["status"] == "pending" and row["available_at"] >= time.time() + 0.05
        assert engine.backend.claim_job("w2", 5.0) is None  # not yet available
        events = _events(engine, rid)
        assert "NODE_RETRY_SCHEDULED" in events
        node = _nodes(engine, rid)["call"]
        assert node["status"] == "pending" and node["attempt"] == 1

        time.sleep(0.2)
        job2 = engine.backend.claim_job("w2", 5.0)
        assert job2 is not None and job2.job_id == job1.job_id
        assert job2.attempts == 2 and job2.lease_version == job1.lease_version + 1
        res = engine.backend.commit_leaf_success(job2, "w2", job2.lease_version, {"key": "k", "attempts": 2})
        assert res.status == "committed" and res.run_status == "success"
        assert _nodes(engine, rid)["call"]["attempt"] == 2

        # exhausted attempts -> failed without retry
        task2 = _method_task("retry_exhaust", "testkit.flaky", {"fail_times": 5},
                             retry={"max_attempts": 1, "delay_seconds": 0})
        rid2 = _submit(engine, task2)
        job3 = engine.backend.claim_job("w1", 5.0)
        assert job3 is not None and job3.run_id == rid2
        out = engine.backend.commit_leaf_failure(job3, "w1", job3.lease_version, FailureInfo(
            status="execution_error", error=err, allow_retry=True, delay_seconds=0,
        ))
        assert out.status == "committed" and out.node_status == "failed" and out.run_status == "failed"
        run2 = engine.backend.get_run_status(rid2)
        assert run2["status"] == "failed" and run2["error"]["code"] == "TESTKIT_FAIL"
        assert "RUN_FAILED" in _events(engine, rid2)

        # business_error is never retried even when attempts remain
        task3 = _method_task("retry_biz", "testkit.flaky", {"fail_times": 5},
                             retry={"max_attempts": 5, "delay_seconds": 0})
        rid3 = _submit(engine, task3)
        job4 = engine.backend.claim_job("w1", 5.0)
        assert job4 is not None and job4.run_id == rid3
        out = engine.backend.commit_leaf_failure(job4, "w1", job4.lease_version, FailureInfo(
            status="business_error", error={"code": "TESTKIT_BUSINESS", "message": "no", "details": []},
            allow_retry=True, delay_seconds=0,
        ))
        assert out.status == "committed" and out.run_status == "failed"
        assert engine.backend.get_run_status(rid3)["status"] == "failed"

        # timeout failures are retryable by default
        task4 = _method_task("retry_timeout", "testkit.flaky", {"fail_times": 5},
                             retry={"max_attempts": 2, "delay_seconds": 0})
        rid4 = _submit(engine, task4)
        job5 = engine.backend.claim_job("w1", 5.0)
        assert job5 is not None and job5.run_id == rid4
        out = engine.backend.commit_leaf_failure(job5, "w1", job5.lease_version, FailureInfo(
            status="timeout", error={"code": "METHOD_TIMEOUT", "message": "t", "details": []},
            allow_retry=True, delay_seconds=0,
        ))
        assert out.status == "retry_scheduled"
        job6 = engine.backend.claim_job("w2", 5.0)
        assert job6 is not None and job6.run_id == rid4
        res = engine.backend.commit_leaf_success(job6, "w2", job6.lease_version, {"ok": True})
        assert res.status == "committed" and res.run_status == "success"
    finally:
        engine.db.dispose()


# ---------------------------------------------------------------------------
# Side-effect recovery matrix & resume
# ---------------------------------------------------------------------------
def test_side_effect_unconfirmed_interrupts_and_resume_requires_confirmation(settings_factory):
    from app.execution.interface import FailureInfo

    engine = _new_engine(settings_factory)
    try:
        engine.plugin_manager.upload_plugin(kit_zip())
        engine.plugin_manager.enable_plugin("testkit", "1.0.0")
        task = _method_task("side_task", "testkit.sideflaky", {"key": "k"})
        rid = _submit(engine, task)  # no Idempotency-Key -> client_key absent
        job = engine.backend.claim_job("w1", 5.0)
        assert job is not None
        err = {"code": "TESTKIT_SIDE_FAIL", "message": "boom", "details": []}
        out = engine.backend.commit_leaf_failure(job, "w1", job.lease_version, FailureInfo(
            status="execution_error", error=err, retry_on=["execution_error", "timeout"],
            side_effect=True, idempotency="client_key", client_key_present=False,
            allow_retry=True, delay_seconds=0,
        ))
        assert out.status == "committed" and out.node_status == "interrupted" and out.run_status == "interrupted"
        run = engine.backend.get_run_status(rid)
        assert run["status"] == "interrupted"
        assert run["error"]["code"] == "SIDE_EFFECT_UNCONFIRMED"
        assert "NODE_EXECUTION_INTERRUPTED" in _events(engine, rid)
        assert "RUN_INTERRUPTED" in _events(engine, rid)
        assert _nodes(engine, rid)["call"]["status"] == "interrupted"

        # resume without confirmation is rejected
        try:
            engine.backend.resume_run(rid)
            raise AssertionError("resume should require confirmation")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "RUN_NOT_RESUMABLE"
            details = getattr(exc, "details", [])
            assert any(d.get("reason") == "SIDE_EFFECT_UNCONFIRMED" for d in details)

        resumed = engine.backend.resume_run(rid, allow_side_effect_retry=True)
        assert resumed["status"] in ("running", "pending", "waiting")
        assert "RUN_RESUMED" in _events(engine, rid)
        job2 = engine.backend.claim_job("w2", 5.0)
        assert job2 is not None and job2.run_id == rid
        assert job2.execution_id == job.execution_id and job2.attempts == 2
        res = engine.backend.commit_leaf_success(job2, "w2", job2.lease_version,
                                                 {"key": "k", "attempts": 2, "applied": True,
                                                  "idempotency_key": ""})
        assert res.status == "committed" and res.run_status == "success"
        nodes = engine.run_service.list_run_nodes(rid, page_size=100)["items"]
        call_nodes = [n for n in nodes if n["node_id"] == "call"]
        assert len(call_nodes) == 1 and call_nodes[0]["status"] == "success" and call_nodes[0]["attempt"] == 2
        start_nodes = [n for n in nodes if n["node_id"] == "start"]
        assert len(start_nodes) == 1 and start_nodes[0]["status"] == "success"
        # terminal run cannot be resumed
        try:
            engine.backend.resume_run(rid, allow_side_effect_retry=True)
            raise AssertionError("expected RUN_NOT_RESUMABLE")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "RUN_NOT_RESUMABLE"
    finally:
        engine.db.dispose()


def test_side_effect_matrix_and_execution_id_idempotency(settings_factory):
    from app.execution.interface import FailureInfo

    engine = _new_engine(settings_factory)
    try:
        engine.plugin_manager.upload_plugin(kit_zip())
        engine.plugin_manager.enable_plugin("testkit", "1.0.0")
        err = {"code": "FAIL", "message": "fail", "details": []}

        # A) client_key present on the Run -> retry allowed while side_effect is idempotent
        task = _method_task("side_keyed", "testkit.sideflaky", {"key": "k"},
                            retry={"max_attempts": 2, "delay_seconds": 0})
        rid = _submit(engine, task, idempotency_scope="api", idempotency_key="client-key-1")
        job = engine.backend.claim_job("w1", 5.0)
        assert job is not None
        out = engine.backend.commit_leaf_failure(job, "w1", job.lease_version, FailureInfo(
            status="execution_error", error=err, side_effect=True, idempotency="client_key",
            client_key_present=True, allow_retry=True, delay_seconds=0,
        ))
        assert out.status == "retry_scheduled"
        job2 = engine.backend.claim_job("w1", 5.0)
        assert job2 is not None and job2.run_id == rid
        # exhausted on the last attempt with key present -> normal failed (not interrupted)
        out2 = engine.backend.commit_leaf_failure(job2, "w1", job2.lease_version, FailureInfo(
            status="execution_error", error=err, side_effect=True, idempotency="client_key",
            client_key_present=True, allow_retry=True, delay_seconds=0,
        ))
        assert out2.status == "committed" and out2.run_status == "failed"
        assert engine.backend.get_run_status(rid)["error"]["code"] == "FAIL"

        # B) side_effect with idempotency none -> interrupted on execution_error
        task2 = _method_task("side_none", "core.db_execute", {
            "sql": "CREATE TABLE IF NOT EXISTS t_none (id INTEGER)",
        }, retry={"max_attempts": 2, "delay_seconds": 0})
        rid2 = _submit(engine, task2)
        job3 = engine.backend.claim_job("w1", 5.0)
        assert job3 is not None and job3.run_id == rid2
        out3 = engine.backend.commit_leaf_failure(job3, "w1", job3.lease_version, FailureInfo(
            status="execution_error", error=err, side_effect=True, idempotency="none",
            client_key_present=True, allow_retry=True, delay_seconds=0,
        ))
        assert out3.status == "committed" and out3.run_status == "interrupted"
        assert engine.backend.get_run_status(rid2)["error"]["code"] == "SIDE_EFFECT_UNCONFIRMED"

        # C) business errors are never interrupted, even for non-idempotent side effects
        task3 = _method_task("side_business", "core.db_execute", {
            "sql": "CREATE TABLE IF NOT EXISTS t_biz (id INTEGER)",
        })
        rid3 = _submit(engine, task3)
        job4 = engine.backend.claim_job("w1", 5.0)
        assert job4 is not None and job4.run_id == rid3
        out4 = engine.backend.commit_leaf_failure(job4, "w1", job4.lease_version, FailureInfo(
            status="business_error", error={"code": "BIZ", "message": "no", "details": []},
            side_effect=True, idempotency="none", allow_retry=True,
        ))
        assert out4.status == "committed" and out4.run_status == "failed"
        assert engine.backend.get_run_status(rid3)["error"]["code"] == "BIZ"

        # D) side_effect with idempotency execution_id -> retry allowed, never interrupted
        man = copy.deepcopy(TESTKIT_MANIFEST)
        man = {
            "plugin_id": "sidepkg", "name": "sidepkg", "version": "1.0.0",
            "engine_api_version": "^1.0", "entrypoint": "__init__.py",
            "methods": [{
                "method_id": "sidepkg.work", "name": "work", "version": "1.0.0",
                "entrypoint": "methods.echo:sideflaky", "input_schema": {"type": "object"},
                "output_schema": {"type": "object"}, "timeout": 10,
                "retry_policy": {"max_attempts": 2, "delay_seconds": 0},
                "idempotency": "execution_id", "side_effect": True,
            }],
        }
        engine.plugin_manager.upload_plugin(zip_bytes(kit_files(man, plugin_id="sidepkg"), top="pkg"))
        engine.plugin_manager.enable_plugin("sidepkg", "1.0.0")
        task4 = _method_task("side_exec", "sidepkg.work", {"key": "k"},
                             retry={"max_attempts": 2, "delay_seconds": 0})
        rid4 = _submit(engine, task4)
        job5 = engine.backend.claim_job("w1", 5.0)
        assert job5 is not None and job5.run_id == rid4
        out5 = engine.backend.commit_leaf_failure(job5, "w1", job5.lease_version, FailureInfo(
            status="execution_error", error=err, side_effect=True, idempotency="execution_id",
            client_key_present=False, allow_retry=True, delay_seconds=0,
        ))
        assert out5.status == "retry_scheduled"
        job6 = engine.backend.claim_job("w2", 5.0)
        assert job6 is not None and job6.run_id == rid4
        out6 = engine.backend.commit_leaf_success(job6, "w2", job6.lease_version,
                                                 {"key": "k", "attempts": 2, "applied": True,
                                                  "idempotency_key": job6.execution_id})
        assert out6.status == "committed" and out6.run_status == "success"
        assert engine.backend.get_run_status(rid4)["output"]["result"]["idempotency_key"] == job6.execution_id
    finally:
        engine.db.dispose()


# ---------------------------------------------------------------------------
# Interrupt / timeout / cancel
# ---------------------------------------------------------------------------
def test_interrupt_execution_duplicate_and_conflict(settings_factory):
    engine = _new_engine(settings_factory)
    try:
        rid = _submit(engine, simple_log_task("int_task"))
        job = engine.backend.claim_job("w1", 5.0)
        assert job is not None
        err = {"code": "MANUAL_INTERRUPT", "message": "stop", "details": []}
        out = engine.backend.interrupt_execution(job, "w1", job.lease_version, err)
        assert out.status == "committed" and out.node_status == "interrupted" and out.run_status == "interrupted"
        # exact duplicate is accepted as duplicate
        dup = engine.backend.interrupt_execution(job, "w1", job.lease_version, err)
        assert dup.status == "committed" and dup.detail == "duplicate"
        # different error -> conflict
        try:
            engine.backend.interrupt_execution(job, "w1", job.lease_version,
                                               {"code": "OTHER", "message": "x", "details": []})
            raise AssertionError("expected NODE_EXECUTION_CONFLICT")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "NODE_EXECUTION_CONFLICT"
        assert engine.backend.get_run_status(rid)["status"] == "interrupted"
    finally:
        engine.db.dispose()


def test_run_timeout_marks_run_failed_and_cancels_jobs(settings_factory):
    engine = _new_engine(settings_factory)
    try:
        rid = _submit(engine, simple_log_task("timeout_task"))
        job = engine.backend.claim_job("w1", 5.0)
        assert job is not None and job.run_id == rid

        # not due yet (default timeout is minutes away)
        assert engine.backend.timeout_due_runs() == []
        # force the run timeout into the past
        with engine.db.transaction() as conn:
            conn.execute(text("UPDATE runs SET run_timeout_at=:t WHERE run_id=:r"),
                         {"t": time.time() - 1.0, "r": rid})
        timed_out = engine.backend.timeout_due_runs()
        assert rid in timed_out
        run = engine.backend.get_run_status(rid)
        assert run["status"] == "failed" and run["error"]["code"] == "RUN_TIMEOUT"
        row = _job_row(engine, job.job_id)
        assert row["status"] == "cancelled" and row["requeued_reason"] == "run_timeout"
        assert row["lease_version"] == job.lease_version + 1
        node = _nodes(engine, rid)["log1"]
        assert node["status"] == "timeout" and node["error"]["code"] == "RUN_TIMEOUT"
        ev = _events(engine, rid)
        assert "JOB_CANCELLED" in ev and "RUN_FAILED" in ev
        # stale worker cannot commit after the run timed out
        res_stale = engine.backend.commit_leaf_success(job, "w1", job.lease_version, {"logged": True})
        assert res_stale.status == "lease_lost"
    finally:
        engine.db.dispose()


def test_cancel_run_with_pending_and_running_jobs_direct(settings_factory):
    engine = _new_engine(settings_factory)
    try:
        # pending jobs -> immediate cancellation
        rid1 = _submit(engine, simple_log_task("cancel_pending"))
        cancelled = engine.backend.cancel_run(rid1)
        assert cancelled["status"] == "cancelled"
        assert _nodes(engine, rid1)["log1"]["status"] == "cancelled"
        assert _nodes(engine, rid1)["log1"]["error"]["code"] == "RUN_CANCELLED"
        with engine.db.read() as conn:
            jobs = conn.execute(text("SELECT status FROM execution_jobs WHERE run_id=:r"), {"r": rid1}).fetchall()
        assert [j._mapping["status"] for j in jobs] == ["cancelled"]
        try:
            engine.backend.cancel_run(rid1)
            raise AssertionError("expected RUN_ALREADY_TERMINAL")
        except Exception as exc:  # noqa: BLE001
            assert getattr(exc, "code", None) == "RUN_ALREADY_TERMINAL"

        # running job -> cancelling until the worker commits (it observes cancel_requested)
        rid2 = _submit(engine, simple_log_task("cancel_running"))
        job = engine.backend.claim_job("w1", 5.0)
        assert job is not None and job.run_id == rid2
        mid = engine.backend.cancel_run(rid2)
        assert mid["status"] == "cancelling" and mid["cancel_requested"] is True
        assert engine.backend.is_execution_cancelled(rid2, job.execution_id) is True
        # cooperative failure commit during cancellation -> node cancelled, run cancelled
        from app.execution.interface import FailureInfo
        out = engine.backend.commit_leaf_failure(job, "w1", job.lease_version, FailureInfo(
            status="business_error", error={"code": "METHOD_CANCELLED", "message": "cancelled", "details": []},
        ))
        assert out.status == "committed" and out.node_status == "cancelled" and out.run_status == "cancelled"
        assert engine.backend.get_run_status(rid2)["status"] == "cancelled"
    finally:
        engine.db.dispose()


# ---------------------------------------------------------------------------
# Worker-driven cancel of a subflow + startup recovery
# ---------------------------------------------------------------------------
def test_subflow_recursive_cancellation_cancels_child_run(client):
    child = {
        "task_id": "cancel_child", "name": "child", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["subflow"],
        "nodes": [start_node(), method_node("wait", "core.delay", inputs={"seconds": 5}), end_node()],
        "edges": [edge("start", "wait"), edge("wait", "end")],
    }
    parent = {
        "task_id": "cancel_parent", "name": "parent", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "sub", "node_type": "subflow", "config": {
                "task_id": "cancel_child", "task_version": "1.0.0",
                "input_mapping": {}, "output_mapping": {}, "failure_policy": "fail_parent",
            }},
            end_node(),
        ],
        "edges": [edge("start", "sub"), edge("sub", "end")],
    }
    publish(client, child)
    publish(client, parent)
    rid = start_run(client, "cancel_parent")["run"]["run_id"]
    child_item = wait_until(
        lambda: next((it for it in client.get("/runs", params={"parent_run_id": rid}).json()["data"]["items"]
                      if it["status"] == "running"), None),
        message="child run running",
    )
    cid = child_item["run_id"]
    # wait until child node actually executing
    wait_until(lambda: run_nodes(client, cid)["wait"]["status"] == "running", message="child delay running")

    r = client.post(f"/runs/{rid}/cancel")
    assert r.status_code == 200 and r.json()["data"]["status"] in ("cancelling", "cancelled")
    child_run = poll_run(client, cid)
    assert child_run["status"] == "cancelled", child_run
    parent_run = poll_run(client, rid)
    assert parent_run["status"] == "cancelled", parent_run
    nodes = run_nodes(client, rid)
    assert nodes["sub"]["status"] == "cancelled"
    assert nodes["sub"]["error"]["code"] == "RUN_CANCELLED"
    c_nodes = run_nodes(client, cid)
    assert c_nodes["wait"]["status"] == "cancelled"
    ev = [e["event_type"] for e in client.get(f"/runs/{rid}/events", params={"page_size": 200}).json()["data"]["items"]]
    assert "RUN_CANCELLED" in ev
    # cancelling a terminal run is rejected
    again = client.post(f"/runs/{rid}/cancel")
    assert again.status_code == 409 and again.json()["error"]["code"] == "RUN_ALREADY_TERMINAL"


def test_startup_recovery_requeues_expired_lease_jobs(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(lease_seconds=0.25, worker_poll_interval=0.02, recovery_interval_seconds=3600)
    eng0 = Engine(settings)
    eng0.task_service.create_task(simple_log_task("recover_task"))
    eng0.task_service.publish("recover_task", "1.0.0")
    res = eng0.run_service.create_run_from_task("recover_task", "1.0.0", {})
    rid = res["run"]["run_id"]
    job = eng0.backend.claim_job("crashed-worker", 0.2)
    assert job is not None and job.run_id == rid
    eng0.db.dispose()
    time.sleep(0.3)

    eng1 = Engine(settings)
    app = create_app(settings=settings, engine=eng1)
    with TestClient(app) as client:
        run = poll_run(client, rid, timeout=10)
        assert run["status"] == "success", run
        ev = [e["event_type"] for e in client.get(f"/runs/{rid}/events", params={"page_size": 200}).json()["data"]["items"]]
        assert "JOB_LEASE_EXPIRED" in ev and "JOB_REQUEUED" in ev and "RUN_RECOVERED" in ev
        assert "NODE_EXECUTION_SUCCEEDED" in ev and "RUN_SUCCEEDED" in ev
        node = run_nodes(client, rid)["log1"]
        assert node["status"] == "success" and node["attempt"] == 2


def test_startup_recovery_interrupts_side_effect_job_and_resume_after_restart(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(lease_seconds=0.25, worker_poll_interval=0.02, recovery_interval_seconds=3600)
    eng0 = Engine(settings)
    eng0.plugin_manager.upload_plugin(kit_zip())
    eng0.plugin_manager.enable_plugin("testkit", "1.0.0")
    task = _method_task("recover_side", "testkit.sideflaky", {"key": "k"})
    rid = _submit(eng0, task)
    job = eng0.backend.claim_job("crashed-worker", 0.2)
    assert job is not None and job.run_id == rid
    eng0.db.dispose()
    time.sleep(0.3)

    eng1 = Engine(settings)
    app = create_app(settings=settings, engine=eng1)
    with TestClient(app) as client:
        # workers must not pick up the interrupted job; run is interrupted at startup recovery
        def _interrupted():
            d = client.get(f"/runs/{rid}").json()["data"]
            return d if d["status"] == "interrupted" else None

        run = wait_until(_interrupted, message="run interrupted after restart", timeout=10)
        assert run["error"]["code"] == "SIDE_EFFECT_UNCONFIRMED"
        ev = [e["event_type"] for e in client.get(f"/runs/{rid}/events", params={"page_size": 200}).json()["data"]["items"]]
        assert "RUN_INTERRUPTED" in ev

        # resume without confirmation is rejected; with confirmation the side effect is retried
        r0 = client.post(f"/runs/{rid}/resume", json={})
        assert r0.status_code == 409 and r0.json()["error"]["code"] == "RUN_NOT_RESUMABLE"
        r1 = client.post(f"/runs/{rid}/resume", json={"confirm_side_effect": True})
        assert r1.status_code == 200, r1.text
        final = poll_run(client, rid, timeout=10)
        assert final["status"] == "success", final
        assert final["output"]["result"]["applied"] is True
        assert final["output"]["result"]["attempts"] == 1
        node = run_nodes(client, rid)["call"]
        assert node["status"] == "success" and node["attempt"] == 2
        # already successful start node was not re-executed
        nodes = client.get(f"/runs/{rid}/nodes", params={"page_size": 100}).json()["data"]["items"]
        assert len([n for n in nodes if n["node_id"] == "start"]) == 1
