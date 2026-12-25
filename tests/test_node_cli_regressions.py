from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore, Event
from time import monotonic, sleep

import pytest

from app import cli
from app.methods.builtin.files import FileAction
from tests.support import publish
from tests.test_core_methods import _task_for_method

URL = "/api/v1/tasks/probe/versions/1.0.0/nodes/m1/test"


def test_node_context(client):
    publish(client, _task_for_method("probe", "core.log", "1.0.0", {"message": {"$ref": "input.msg"}}))
    response = client.post(URL, json={"context": {"input": {"msg": "resolved"}}})
    assert response.json()["data"]["output"]["message"] == "resolved"
    override = {"inputs": {"message": {"$ref": "loop.value"}}, "context": {"loop": {"value": "new"}}}
    assert client.post(URL, json=override).json()["data"]["output"]["message"] == "new"
    missing = client.post(URL, json={})
    assert missing.status_code == 200
    data = missing.json()["data"]
    assert data["status"] == "failed" and data["output"] is None and data["logs"] == []
    assert data["error"]["code"] == "CONTEXT_REF_NOT_FOUND"
    assert data["error"]["failure_class"] == "business_error"
    assert client.post(URL, json={"inputs": {}}).status_code == 422
    missing_secret = client.post(URL, json={"context": {"input": {"msg": {"$secret": "missing"}}}})
    assert missing_secret.json()["data"]["error"]["code"] == "SECRET_NOT_FOUND"


def test_node_request_types(client):
    publish(client, _task_for_method("probe", "core.log", "1.0.0", {"message": "default"}))
    for body in ({"inputs": None}, {"inputs": []}, {"context": None}, {"context": {"bad": {}}},
                 {"context": {"input": []}}, {"allow_side_effects": 1}):
        response = client.post(URL, json=body)
        assert response.status_code == 400, body
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_file_timeout_releases_request_before_worker(client, engine, monkeypatch):
    engine.settings.node_test_timeout_seconds = 1
    publish(client, _task_for_method("probe", "core.file_list", "1.0.0", {}))
    monkeypatch.setattr(engine.db.workdirs, "file_slots", BoundedSemaphore(1))
    entered, unblock = Event(), Event()
    paths = []

    def blocked(self, ctx, inputs):
        path = Path(ctx.work_scope.directory(ctx))
        paths.append(path)
        entered.set()
        assert unblock.wait(8)
        (path / "late").write_text("done")
        return {"items": [], "next_after": None}

    monkeypatch.setattr(FileAction, "run", blocked)
    with ThreadPoolExecutor(1) as pool:
        response = pool.submit(client.post, URL, json={})
        try:
            assert entered.wait(3)
            result = response.result(timeout=3)
            assert result.status_code == 504
            assert result.json()["error"]["code"] == "NODE_TEST_TIMEOUT"
            assert engine.db.node_tests == 0 and paths[0].exists()
            assert client.post(URL, json={}).status_code == 429
        finally:
            unblock.set()
    deadline = monotonic() + 3
    while paths[0].parent.exists() and monotonic() < deadline:
        sleep(0.01)
    assert not paths[0].parent.exists()
    assert client.post(URL, json={}).json()["data"]["status"] == "success"


@pytest.mark.parametrize("value,expected", [
    (None, ["migrate"]), ("", ["migrate"]), ("true", ["migrate", "seed"]),
    ("false", []), ("TRUE", []), ("1", []), (" ", []),
])
def test_cli_flags(monkeypatch, value, expected):
    calls = []
    for key in ("ENGINE_RUN_MIGRATIONS", "ENGINE_SEED_EXAMPLES"):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(cli, "migrate", lambda: calls.append("migrate"))
    monkeypatch.setattr(cli, "seed_examples", lambda: calls.append("seed"))
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: calls.append("serve"))
    cli.main(["serve"])
    assert calls == [*expected, "serve"]
    calls.clear()
    cli.main(["serve", "--no-migrate", "--seed-examples"])
    assert calls == ["seed", "serve"]
