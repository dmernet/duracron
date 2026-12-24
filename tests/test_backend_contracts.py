"""Document 19 integration and boundary tests with isolated SQLite stores."""
import asyncio
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import text

from app.backends import BackendFactories
from app.core.config import Settings
from app.core.errors import EngineError
from app.engine import Engine
from app.methods.base import MethodContext
from app.plugins.backend import (
    Invocation, InvocationResult, MethodDescriptor, MethodRef, PackageRef, PluginKey, invoke_plugin,
)
from app.plugins.inprocess import InProcessBackend
from app.rate_limit import InMemoryRateLimitBackend
from app.storage.database import SQLiteDatabaseBackend
from support import (
    TESTKIT_MANIFEST, create_route, http_trigger_task, kit_files, kit_zip, log_node,
    poll_run_backend, publish, simple_log_task, zip_bytes,
)
from tests.test_backend_recovery import _method_task, _submit

KEY = PluginKey("testkit", "1.0.0")
REF = MethodRef("testkit", "1.0.0", "testkit.echo", "1.0.0")


@pytest.mark.parametrize("setting,value", [
    ("ENGINE_PLUGIN_EXECUTION_BACKEND", "remote"),
    ("ENGINE_RATE_LIMIT_BACKEND", " "),
    ("ENGINE_DATABASE_URL", "postgresql://name:not-for-logs@example/db"),
    ("ENGINE_BUSINESS_DATABASE_URL", "sqlite:///:memory:"),
])
def test_preflight(setting, value, tmp_path):
    root = tmp_path / "absent"
    env = dict(os.environ, ENGINE_DATA_DIR=str(root), ENGINE_SEED_EXAMPLES="true")
    env[setting] = value
    result = subprocess.run([sys.executable, "-m", "app.backends"], env=env,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode and setting in result.stderr
    assert "not-for-logs" not in result.stderr and not root.exists()


def test_aliases_and_defaults(tmp_path):
    data = tmp_path / "a.db"
    data.touch()
    other = tmp_path / "b.db"
    other.hardlink_to(data)
    for path in (data, other):
        with pytest.raises(ValueError, match="separate"):
            Settings(database_url=f"sqlite:///{data}", business_database_url=f"sqlite+pysqlite:///{path}")
    other.unlink()
    other.symlink_to(data)
    with pytest.raises(ValueError, match="separate"):
        Settings(database_url=f"sqlite:///{data}", business_database_url=f"sqlite:///{other}")
    cfg = Settings(database_url=f"sqlite+pysqlite:///{data}", plugin_execution_backend=" InProcess ")
    assert cfg.plugin_execution_backend == "inprocess"
    assert Path(cfg.business_db_path) == tmp_path / "business.db"


async def test_cleanup_on_startup_failure(settings, monkeypatch):
    closed = []

    class Store(SQLiteDatabaseBackend):
        def dispose(self):
            closed.append("db")
            super().dispose()

    class Limiter(InMemoryRateLimitBackend):
        def close(self):
            closed.append("limiter")

    class Plugins(InProcessBackend):
        async def shutdown(self):
            closed.append("plugins")
            await super().shutdown()

    engine = Engine(settings, factories=BackendFactories(database=Store, rate_limit=Limiter, plugins=Plugins))

    async def broken():
        raise RuntimeError("startup fault")

    monkeypatch.setattr(engine.schedule_service, "start", broken)
    with pytest.raises(RuntimeError, match="startup fault"):
        await engine.startup()
    await engine.shutdown()
    assert closed == ["plugins", "limiter", "db"]
    assert not engine.worker_pool.any_alive()


def test_business_factory_failure_disposes_engine(settings):
    closed = []

    class Store(SQLiteDatabaseBackend):
        def dispose(self):
            closed.append(True)
            super().dispose()

    def fail(url):
        raise ValueError("business adapter fault")

    with pytest.raises(ValueError, match="adapter fault"):
        Engine(settings, factories=BackendFactories(database=Store, business=fail))
    assert closed == [True]


def test_independent_business(engine):
    engine.business.execute("CREATE TABLE runs (marker TEXT)")
    engine.business.execute("INSERT INTO runs VALUES (?)", ["separate"])
    assert engine.business.query("SELECT marker FROM runs")["rows"] == [{"marker": "separate"}]
    with pytest.raises(EngineError):
        engine.business.query("SELECT run_id FROM runs")
    with engine.db.read() as conn:
        assert conn.execute(text("SELECT count(run_id) FROM runs")).scalar() == 0


def test_atomic_claim_and_rollback(engine, monkeypatch):
    rid = _submit(engine, simple_log_task())
    with monkeypatch.context() as patch:
        def fault(*args):
            raise RuntimeError("after mutation")
        patch.setattr(engine.backend, "_event_tx", fault)
        with pytest.raises(RuntimeError, match="after mutation"):
            engine.backend.claim_job("bad", 10)
    gate = threading.Barrier(2)

    def claim(name):
        gate.wait(timeout=5)
        return engine.backend.claim_job(name, 10)

    with ThreadPoolExecutor(2) as pool:
        jobs = list(pool.map(claim, ["a", "b"]))
    assert jobs.count(None) == 1
    j = next(j for j in jobs if j)
    assert j.run_id == rid and j.attempts == j.lease_version == 1
    owner = "a" if jobs[0] else "b"
    with engine.db.transaction() as conn:
        expiry = conn.execute(text("SELECT locked_until FROM execution_jobs")).scalar_one()
        assert not engine.db.leases.renew_tx(conn, j.job_id, owner, 1, expiry, 10)
        assert engine.db.leases.guard_commit_tx(conn, j, owner, 1, expiry)[0] == "lost"
        assert engine.db.leases.guard_expired_tx(conn, j.job_id, 1, expiry)
        assert not engine.db.leases.guard_expired_tx(conn, j.job_id, 2, expiry)


async def test_response_survives_two_restarts(settings):
    eng = Engine(settings)
    rid = _submit(eng, http_trigger_task(after=[log_node("later", "later", {})]), trigger_source="webhook")
    j = eng.backend.claim_job("first", 10)
    eng.backend.commit_leaf_success(j, "first", j.lease_version, j.input)
    response = eng.backend.get_response(rid)
    assert response and eng.backend.get_run_status(rid)["status"] != "success"
    await eng.shutdown()
    for _ in range(2):
        eng = Engine(settings)
        await eng.startup()
        try:
            assert (await asyncio.to_thread(poll_run_backend, eng.backend, rid))["status"] == "success"
            assert eng.backend.get_response(rid) == response
        finally:
            await eng.shutdown()


def test_limiter_atomicity_and_isolation():
    gate = threading.Barrier(32)
    limiter = InMemoryRateLimitBackend()

    def consume(_):
        gate.wait(timeout=10)
        return limiter.check_and_consume("r", 5, 120)[0]

    with ThreadPoolExecutor(32) as pool:
        assert sum(pool.map(consume, range(32))) == 5
    assert limiter.check_and_consume("r", 5, 120) == (False, 60)
    assert limiter.check_and_consume("r", 6, 121) == (True, 0)
    assert limiter.check_and_consume("r2", 5, 121) == (True, 0)
    assert InMemoryRateLimitBackend().check_and_consume("r", 5, 121) == (True, 0)
    assert limiter.check_and_consume("r", 0, 121) == (True, 0)


def test_actual_retry_header(api):
    client = api.client
    api.engine.settings.route_rate_limit_per_minute = 2
    publish(client, http_trigger_task("limited"))
    create_route(client, "limit", "limited")
    create_route(client, "off", "limited", config={"rate_limit": {"requests_per_minute": 0}})
    for now, expected in [(120, None), (120.1, None), (120.2, "60"), (179.99, "1"), (180, None)]:
        api.engine.clock = lambda: now
        r = client.post("/webhooks/limit", json={}, headers={"Idempotency-Key": "replay"})
        assert r.status_code == (429 if expected else 200), r.text
        assert r.headers.get("retry-after") == expected
        if expected:
            assert r.json()["error"]["code"] == "ROUTE_RATE_LIMITED"
    for _ in range(3):
        assert client.post("/webhooks/off", json={}).status_code == 200


async def test_fake_backend_no_import(settings):
    class Fake:
        loaded = False

        def load(self, package):
            assert package.key == KEY
            self.loaded = True

        def get_methods(self, key):
            if not self.loaded:
                return ()
            return tuple(MethodDescriptor(MethodRef("testkit", "1.0.0", m["method_id"], m["version"]), m)
                         for m in TESTKIT_MANIFEST["methods"])

        async def execute(self, request, host):
            assert request.ref == REF
            assert Invocation.from_dict(json.loads(json.dumps(request.to_dict()))) == request
            return InvocationResult("success", {"echo": request.inputs})

        def cancel(self, invocation_id):
            pass

        def unload(self, key):
            self.loaded = False

        async def shutdown(self):
            self.unload(KEY)

    fake = Fake()
    eng = Engine(settings, factories=BackendFactories(plugins=lambda: fake))
    files = kit_files()
    files["__init__.py"] = 'raise RuntimeError("must not import")'
    eng.plugin_manager.upload_plugin(zip_bytes(files, top="pkg"))
    eng.plugin_manager.enable_plugin("testkit", "1.0.0")
    await eng.startup()
    try:
        rid = _submit(eng, _method_task("fake", "testkit.echo", {"text": "中文", "empty": None}))
        assert (await asyncio.to_thread(poll_run_backend, eng.backend, rid))["status"] == "success"
    finally:
        await eng.shutdown()
    assert not fake.loaded


def test_activation_rollback(engine, monkeypatch):
    engine.plugin_manager.upload_plugin(kit_zip())
    def fail(*args, **kw):
        raise RuntimeError("publication fault")
    monkeypatch.setattr(engine.registry, "find_method_conflicts", fail)
    with pytest.raises(RuntimeError, match="publication fault"):
        engine.plugin_manager.enable_plugin("testkit", "1.0.0")
    assert engine.plugin_backend.get_methods(KEY) == ()
    assert engine.plugin_manager.get_plugin_version("testkit", "1.0.0")["status"] == "uploaded"


async def test_pinned_thread_and_late_cancel(tmp_path, monkeypatch):
    import app.plugins.inprocess as impl
    from app.plugins.loader import LoadedPlugin, PluginMethod
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    def fn(ctx, inputs):
        if inputs["block"]:
            entered.set()
            assert release.wait(5)
            done.set()
        return {"key": ctx.idempotency_key}

    method = PluginMethod(fn, TESTKIT_MANIFEST["methods"][0], "testkit", "1.0.0")
    runtime = LoadedPlugin("testkit", "1.0.0", "test_runtime_fixture", str(tmp_path),
                           {("testkit.echo", "1.0.0"): method})
    monkeypatch.setattr(impl, "load_plugin", lambda *a, **kw: runtime)
    backend = InProcessBackend()
    backend.load(PackageRef(KEY, str(tmp_path), {"methods": TESTKIT_MANIFEST["methods"][:1]}))
    ctx = MethodContext("run", "node", "exec", idempotency_key="key")
    a = asyncio.create_task(invoke_plugin(backend, REF, ctx, {"block": True}))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        old_id = next(iter(backend._active))
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        assert ctx.is_cancelled()
        retry = MethodContext("run", "node", "exec", attempt=2, idempotency_key="key")
        backend.cancel(old_id)
        result = await invoke_plugin(backend, REF, retry, {"block": False})
        assert result.output == {"key": "key"} and not retry.is_cancelled()
        backend.unload(KEY)
        assert KEY in backend._loaded
    finally:
        release.set()
        await backend.shutdown()
    assert await asyncio.to_thread(done.wait, 5)


def test_node_test_deadline_and_method_outcomes(api):
    files = kit_files()
    files["methods/echo.py"] += """
async def echo(ctx, inputs):
    if inputs.get("wait"):
        await ctx.sleep(10)
    if inputs.get("internal"):
        return {"__duracron_result__": True, "status": "timeout", "error": {"code": "PLUGIN_TIMEOUT"}}
    token = ctx.get_secret("test_token")
    ctx.log(token)
    artifact = ctx.store_artifact("test.bin", b"abc")
    return {"status": "ordinary", "token": token, "bytes": len(ctx.read_artifact(artifact["artifact_id"]))}
"""
    client, eng = api.client, api.engine
    assert client.post("/api/v1/secrets", json={"name": "test_token", "value": "unique-private-token"}).status_code == 201
    eng.plugin_manager.upload_plugin(zip_bytes(files, top="pkg"))
    eng.plugin_manager.enable_plugin("testkit", "1.0.0")
    publish(client, _method_task("probe", "testkit.echo", {}))
    url = "/api/v1/tasks/probe/versions/1.0.0/nodes/call/test"
    r = client.post(url, json={})
    assert r.json()["data"]["output"] == {"status": "ordinary", "token": "***", "bytes": 3}, r.text
    assert "unique-private-token" not in r.text
    r = client.post(url, json={"inputs": {"internal": True}})
    assert r.status_code == 200 and r.json()["data"]["status"] == "timeout"
    eng.settings.node_test_timeout_seconds = 1
    r = client.post(url, json={"inputs": {"wait": True}})
    assert r.status_code == 504 and r.json()["error"]["code"] == "NODE_TEST_TIMEOUT", r.text
    with eng.db.read() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM runs")).scalar() == 0
    rid = eng.run_service.create_run_from_task("probe", "1.0.0", {})["run"]["run_id"]
    run = poll_run_backend(eng.backend, rid)
    assert run["status"] == "success" and run["output"]["result"]["token"] == "***"


async def test_two_versions_after_restart(settings):
    eng = Engine(settings)
    eng.plugin_manager.upload_plugin(kit_zip())
    eng.plugin_manager.enable_plugin("testkit", "1.0.0")
    rid = _submit(eng, _method_task("old", "testkit.echo", {"value": "old"}))
    eng.plugin_manager.disable_plugin("testkit", "1.0.0")
    manifest = json.loads(json.dumps(TESTKIT_MANIFEST))
    for m in manifest["methods"]:
        m["version"] = "2.0.0"
    files = kit_files(manifest, version="2.0.0")
    files["methods/echo.py"] += '\ndef echo(ctx, inputs): return {"version": 2}\n'
    eng.plugin_manager.upload_plugin(zip_bytes(files, top="pkg"))
    eng.plugin_manager.enable_plugin("testkit", "2.0.0")
    await eng.shutdown()
    eng = Engine(settings)
    await eng.startup()
    try:
        old = await asyncio.to_thread(poll_run_backend, eng.backend, rid)
        assert old["output"]["result"]["echo"] == {"value": "old"}
        assert eng.registry.get_method_row("testkit.echo", "1.0.0")["status"] == "disabled"
        task = _method_task("new", "testkit.echo", {})
        task["nodes"][1]["config"]["method_version"] = "2.0.0"
        new = await asyncio.to_thread(poll_run_backend, eng.backend, _submit(eng, task))
        assert new["output"]["result"] == {"version": 2}
    finally:
        await eng.shutdown()


def test_single_flight_load(engine, monkeypatch):
    import app.plugins.inprocess as impl
    installed = engine.plugin_manager.upload_plugin(kit_zip())
    path = engine.plugin_manager.get_plugin_version("testkit", "1.0.0")["install_path"]
    assert installed["status"] == "uploaded"
    real = impl.load_plugin
    calls = []
    gate = threading.Barrier(8)

    def counted(*args, **kwargs):
        calls.append(True)
        return real(*args, **kwargs)

    def load(_):
        gate.wait(timeout=5)
        engine.plugin_backend.load(PackageRef(KEY, path, TESTKIT_MANIFEST))

    monkeypatch.setattr(impl, "load_plugin", counted)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(load, range(8)))
    assert len(calls) == 1
    engine.plugin_backend.unload(KEY)


def test_concurrent_admission_and_ticks(api):
    import time
    from tests.test_schedule import _schedule_task, _create_schedule, _force_next, _runs_for_schedule
    client, eng = api.client, api.engine
    publish(client, _schedule_task())
    schedule = _create_schedule(client)
    sid = schedule["schedule_id"]
    _force_next(eng, sid, time.time() - 1)
    gate = threading.Barrier(2)

    def tick(_):
        gate.wait(timeout=5)
        eng.schedule_service.tick()

    def submit(_):
        gate.wait(timeout=5)
        result = eng.run_service.create_run_from_task(
            schedule["task_id"], "1.0.0", {}, idempotency_scope="api",
            idempotency_key="same-key", request_hash="same-hash")
        return result["run"]["run_id"]

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(tick, range(2)))
        assert len(_runs_for_schedule(client, sid)) == 1
        assert len(set(pool.map(submit, range(2)))) == 1


def test_authenticated_workflow_and_restart(settings):
    """Smoke the public HTTP surface with normal app lifespan and real files."""
    from fastapi.testclient import TestClient
    from app.main import create_app
    from support import method_node, upload_plugin
    settings.response_timeout_seconds = 5
    for boot in range(2):
        app = create_app(settings=settings)
        app.state.engine.clock = lambda: 120.1
        with TestClient(app) as client:
            assert client.get("/healthz").status_code == 200
            if boot == 0:
                assert upload_plugin(client, kit_zip()).status_code == 201
                assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
                assert client.post("/api/v1/secrets", json={"name": "auth_test", "value": "secret123"}).status_code == 201
                task = http_trigger_task("combined", before=[
                    method_node("select_data", "core.db_query", "1.0.0", {"sql": "SELECT 42 AS answer"}),
                    method_node("echo", "testkit.echo", "1.0.0", {"rows": {"$ref": "nodes.select_data.output.rows"}}),
                ], body={"rows": {"$ref": "nodes.echo.output.echo.rows"}})
                publish(client, task)
                create_route(client, "combined", "combined", config={
                    "rate_limit": {"requests_per_minute": 1},
                    "auth": {"type": "header", "header": "X-Token", "secret_name": "auth_test"},
                })
            assert client.post("/webhooks/combined", json={}).status_code == 401
            headers = {"X-Token": "secret123"}
            r = client.post("/webhooks/combined", headers=headers, json={})
            assert r.status_code == 200 and r.json() == {"rows": [{"answer": 42}]}, r.text
            assert client.post("/webhooks/combined", headers=headers, json={}).status_code == 429


def test_alembic_override_and_bad_url(tmp_path):
    base = tmp_path / "untouched.db"
    override = tmp_path / "target.db"
    env = dict(os.environ, ENGINE_DATABASE_URL=f"sqlite:///{base}")
    args = [sys.executable, "-m", "alembic", "-x"]
    subprocess.run(args + [f"url=sqlite:///{override}", "upgrade", "head"], env=env, check=True)
    assert override.exists() and not base.exists()
    for extra in ([], ["--sql"]):
        result = subprocess.run(args + ["url=postgresql://user:bad-pass@localhost/db", "upgrade", "head", *extra],
                                env=env, capture_output=True, text=True)
        assert result.returncode and "ENGINE_DATABASE_URL" in result.stderr
        assert "bad-pass" not in result.stderr and not base.exists()


def test_checkpoint_failure_rolls_back_completion(engine, monkeypatch):
    rid = _submit(engine, simple_log_task("checkpoint_fault"))
    job = engine.backend.claim_job("worker", 60)
    def fail(*args, **kwargs):
        raise RuntimeError("checkpoint fault")
    with monkeypatch.context() as patch:
        patch.setattr(engine.backend, "_save_checkpoint_tx", fail)
        with pytest.raises(RuntimeError, match="checkpoint fault"):
            engine.backend.commit_leaf_success(job, "worker", job.lease_version, {"logged": True})
    assert engine.backend.get_response(rid) is None
    with engine.db.read() as conn:
        assert conn.execute(text("SELECT status FROM execution_jobs")).scalar_one() == "running"
    outcome = engine.backend.commit_leaf_success(job, "worker", job.lease_version, {"logged": True})
    assert outcome.run_status == "success"
