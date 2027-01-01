"""Shared helpers for the DuraCron test-suite (no app imports needed)."""
from __future__ import annotations

import io
import json
import os
import time
import zipfile
from typing import Any, Iterable, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES_DIR = os.path.join(BASE_DIR, "tests", "fixtures")

TERMINAL_STATUSES = ("success", "failed", "cancelled", "interrupted")
ACTIVE_STATUSES = ("pending", "running", "waiting", "cancelling")


# ---------------------------------------------------------------------------
# Task building helpers
# ---------------------------------------------------------------------------
def method_node(node_id: str, method_id: str, method_version: str = "1.0.0", inputs: Optional[dict] = None,
                **extra: Any) -> dict:
    cfg: dict[str, Any] = {"method_id": method_id, "method_version": method_version, "inputs": inputs or {}}
    cfg.update(extra)
    return {"node_id": node_id, "node_type": "method", "config": cfg}


def log_node(node_id: str, message: str = "log", data: Any = None, **extra: Any) -> dict:
    inputs: dict[str, Any] = {"message": message}
    if data is not None:
        inputs["data"] = data
    return method_node(node_id, "core.log", "1.0.0", inputs, **extra)


def start_node() -> dict:
    return {"node_id": "start", "node_type": "start", "config": {}}


def end_node(node_id: str = "end", output_mapping: Optional[dict] = None) -> dict:
    cfg: dict[str, Any] = {}
    if output_mapping is not None:
        cfg["output_mapping"] = output_mapping
    return {"node_id": node_id, "node_type": "end", "config": cfg}


def edge(source: str, target: str, source_port: str = "out", target_port: str = "in") -> dict:
    return {"source": source, "source_port": source_port, "target": target, "target_port": target_port}


def simple_log_task(task_id: str = "test_log", version: str = "1.0.0", **overrides: Any) -> dict:
    task = {
        "task_id": task_id,
        "name": f"Task {task_id}",
        "version": version,
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            log_node("log1", "hello", {"$ref": "input"}),
            end_node(),
        ],
        "edges": [edge("start", "log1"), edge("log1", "end")],
    }
    task.update(overrides)
    return task


def http_trigger_task(task_id: str = "test_http", version: str = "1.0.0", *,
                      status_code: int = 200, headers: Optional[dict] = None,
                      body: Optional[dict] = None, with_response: bool = True,
                      before: Optional[list] = None, after: Optional[list] = None,
                      trigger_types: Optional[list] = None, input_schema: Optional[dict] = None) -> dict:
    """start -> [before nodes...] -> respond -> [after nodes...] -> end (all linear by default)."""
    nodes: list[dict] = [start_node()]
    edges: list[dict] = []
    chain: list[str] = ["start"]
    for n in before or []:
        nodes.append(n)
        chain.append(n["node_id"])
    if with_response:
        nodes.append({
            "node_id": "respond",
            "node_type": "response",
            "config": {
                "status_code": status_code,
                "headers": headers if headers is not None else {"Content-Type": "application/json"},
                "body": body if body is not None else {
                    "success": True,
                    "data": {"echo": {"$ref": "input"}},
                    "error": None,
                },
            },
        })
        chain.append("respond")
    for n in after or []:
        nodes.append(n)
        chain.append(n["node_id"])
    nodes.append(end_node())
    chain.append("end")
    for a, b in zip(chain, chain[1:]):
        edges.append(edge(a, b))
    return {
        "task_id": task_id,
        "name": f"Task {task_id}",
        "version": version,
        "entry_node_id": "start",
        "trigger_types": trigger_types or ["api", "webhook"],
        "input_schema": input_schema if input_schema is not None else {},
        "nodes": nodes,
        "edges": edges,
    }


# ---------------------------------------------------------------------------
# Test plugin ("testkit") source files
# ---------------------------------------------------------------------------
TESTKIT_INIT = '''"""Testkit plugin used by the automated test-suite."""
'''


TESTKIT_METHODS_INIT = ""


TESTKIT_METHODS = '''"""Methods for the testkit plugin (retry / idempotency / side-effect scenarios)."""
from __future__ import annotations

import time
from typing import Any

from app.methods.base import MethodBusinessError, MethodExecutionError

# (execution_id) -> attempts observed so far in this process
_ATTEMPTS: dict[str, int] = {}


def echo(context: Any, inputs: dict) -> dict:
    context.log("testkit.echo", **{"in": inputs})
    return {"echo": inputs, "run_id": context.run_id, "execution_id": context.execution_id,
            "attempt": context.attempt, "idempotency_key": context.idempotency_key or ""}


def flaky(context: Any, inputs: dict) -> dict:
    """Fail the first ``fail_times`` attempts of one execution, then succeed."""
    key = context.execution_id
    count = _ATTEMPTS.get(key, 0) + 1
    _ATTEMPTS[key] = count
    fail_times = int(inputs.get("fail_times", 0))
    kind = inputs.get("error_kind", "execution")
    if count <= fail_times:
        if kind == "business":
            raise MethodBusinessError("TESTKIT_BUSINESS", f"business rejection on attempt {count}")
        if kind == "timeout":
            raise MethodExecutionError("TESTKIT_TIMEOUT_LIKE", f"timeout-like failure on attempt {count}")
        raise MethodExecutionError("TESTKIT_FAIL", f"execution failure on attempt {count}")
    return {"key": inputs.get("key", "k"), "attempts": count, "idempotency_key": context.idempotency_key or ""}


def sideflaky(context: Any, inputs: dict) -> dict:
    """Side-effecting method that records applied work per idempotency key."""
    key = context.execution_id
    count = _ATTEMPTS.get(key, 0) + 1
    _ATTEMPTS[key] = count
    fail_times = int(inputs.get("fail_times", 0))
    if count <= fail_times:
        raise MethodExecutionError("TESTKIT_SIDE_FAIL", f"side-effect failure on attempt {count}")
    return {"key": inputs.get("key", "k"), "attempts": count, "applied": True,
            "idempotency_key": context.idempotency_key or ""}


def blocker(context: Any, inputs: dict) -> dict:
    """Blocks until cancelled or until ``seconds`` passed; observes cooperative cancel."""
    seconds = float(inputs.get("seconds", 5.0))
    deadline = time.time() + seconds
    while time.time() < deadline:
        if context.is_cancelled():
            raise MethodBusinessError("TESTKIT_BLOCK_CANCELLED", "cancelled while blocking")
        time.sleep(0.02)
    return {"waited": True, "seconds": seconds}
'''


TESTKIT_MANIFEST = {
    "plugin_id": "testkit",
    "name": "Testkit Plugin",
    "version": "1.0.0",
    "description": "Test-only plugin with flaky / side-effecting methods",
    "engine_api_version": "^1.0",
    "entrypoint": "__init__.py",
    "methods": [
        {
            "method_id": "testkit.echo",
            "name": "echo",
            "version": "1.0.0",
            "entrypoint": "methods.echo:echo",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "timeout": 10,
            "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "none",
            "side_effect": False,
        },
        {
            "method_id": "testkit.flaky",
            "name": "flaky",
            "version": "1.0.0",
            "entrypoint": "methods.echo:flaky",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "timeout": 10,
            "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "none",
            "side_effect": False,
        },
        {
            "method_id": "testkit.sideflaky",
            "name": "sideflaky",
            "version": "1.0.0",
            "entrypoint": "methods.echo:sideflaky",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "timeout": 10,
            "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "client_key",
            "side_effect": True,
        },
        {
            "method_id": "testkit.blocker",
            "name": "blocker",
            "version": "1.0.0",
            "entrypoint": "methods.echo:blocker",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "timeout": 30,
            "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "none",
            "side_effect": False,
        },
    ],
}


def zip_bytes(files: dict[str, Any], top: str = "") -> bytes:
    """Build a ZIP archive from {relative_path: str|bytes}."""
    buf = io.BytesIO()
    prefix = f"{top}/" if top else ""
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(prefix + rel, data)
    return buf.getvalue()


def kit_files(manifest: Optional[dict] = None, *, plugin_id: str = "testkit",
                  version: str = "1.0.0", top: str = "testkit_plugin") -> dict[str, Any]:
    man = json.loads(json.dumps(manifest or TESTKIT_MANIFEST))
    man["plugin_id"] = plugin_id
    man["version"] = version
    for m in man["methods"]:
        m["entrypoint"] = m["entrypoint"]  # functions live in methods/echo.py
        if m["entrypoint"].startswith("methods.echo:"):
            m["entrypoint"] = "methods.echo:" + m["entrypoint"].split(":", 1)[1]
    return {
        "manifest.json": json.dumps(man, ensure_ascii=False, indent=2),
        "__init__.py": TESTKIT_INIT,
        "methods/__init__.py": TESTKIT_METHODS_INIT,
        "methods/echo.py": TESTKIT_METHODS,
        "requirements.txt": "# test plugin: standard library only\n",
    }


def kit_zip(manifest: Optional[dict] = None, **kw: Any) -> bytes:
    return zip_bytes(kit_files(manifest, **kw), top=kw.get("top", "testkit_plugin"))


def plugin_dir_files(src_dir: str, top: str) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for root, _dirs, names in os.walk(src_dir):
        if "__pycache__" in root:
            continue
        for name in names:
            if name.endswith(".pyc"):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, src_dir).replace("\\", "/")
            with open(full, "rb") as fh:
                files[rel] = fh.read()
    return files


def upload_plugin(client: Any, data: bytes, filename: str = "plugin.zip") -> Any:
    return client.post("/plugins/upload", files={"file": (filename, data, "application/zip")})


def publish(client: Any, task: dict) -> dict:
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, f"create task failed: {r.status_code} {r.text}"
    r = client.post(f"/tasks/{task['task_id']}/versions/{task['version']}/publish")
    assert r.status_code == 200, f"publish failed: {r.status_code} {r.text}"
    return r.json()["data"]


def create_and_publish(client: Any, task: dict) -> dict:
    return publish(client, task)


def start_run(client: Any, task_id: str, version: str = "1.0.0", input_data: Any = None,
              headers: Optional[dict] = None, expect: int = 201) -> dict:
    kw: dict[str, Any] = {"json": {"input": input_data if input_data is not None else {}}}
    if headers:
        kw["headers"] = headers
    r = client.post(f"/tasks/{task_id}/versions/{version}/run", **kw)
    assert r.status_code in (200, 201), f"run failed: {r.status_code} {r.text}"
    if expect is not None:
        assert r.status_code == expect, r.text
    return r.json()["data"]


def poll_run(client: Any, run_id: str, timeout: float = 10.0,
             statuses: Iterable[str] = TERMINAL_STATUSES) -> dict:
    wanted = set(statuses)
    deadline = time.time() + timeout
    last: Any = None
    while time.time() < deadline:
        r = client.get(f"/runs/{run_id}")
        assert r.status_code == 200, r.text
        last = r.json()["data"]
        if last["status"] in wanted:
            return last
        time.sleep(0.03)
    raise AssertionError(f"run {run_id} did not reach {sorted(wanted)} in {timeout}s; last={last}")


def poll_run_backend(backend: Any, run_id: str, timeout: float = 10.0,
                     statuses: Iterable[str] = TERMINAL_STATUSES) -> dict:
    wanted = set(statuses)
    deadline = time.time() + timeout
    last: Any = None
    while time.time() < deadline:
        last = backend.get_run_status(run_id)
        if last and last["status"] in wanted:
            return last
        time.sleep(0.03)
    raise AssertionError(f"run {run_id} did not reach {sorted(wanted)}; last={last}")


def run_nodes(client: Any, run_id: str) -> dict[str, dict]:
    r = client.get(f"/runs/{run_id}/nodes", params={"page_size": 500})
    assert r.status_code == 200, r.text
    return {n["node_id"]: n for n in r.json()["data"]["items"]}


def run_node_list(client: Any, run_id: str) -> list[dict]:
    r = client.get(f"/runs/{run_id}/nodes", params={"page_size": 500})
    assert r.status_code == 200, r.text
    return r.json()["data"]["items"]


def run_events(client: Any, run_id: str) -> list[dict]:
    r = client.get(f"/runs/{run_id}/events", params={"page_size": 500})
    assert r.status_code == 200, r.text
    return r.json()["data"]["items"]


def event_types(client: Any, run_id: str) -> list[str]:
    return [e["event_type"] for e in run_events(client, run_id)]


def create_route(client: Any, path: str, task_id: str, version: str = "1.0.0", method: str = "POST",
                 name: Optional[str] = None, config: Optional[dict] = None, enabled: bool = True,
                 expect: int = 201) -> dict:
    body: dict[str, Any] = {
        "name": name or f"route {path}",
        "path": path,
        "http_method": method,
        "task_id": task_id,
        "task_version": version,
        "enabled": enabled,
    }
    if config is not None:
        body["config"] = config
    r = client.post("/routes", json=body)
    assert r.status_code == expect, f"route create: {r.status_code} {r.text}"
    return r.json().get("data") if expect < 300 else r.json()


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.02, message: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {message}")
