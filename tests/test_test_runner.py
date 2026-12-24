"""Tests for the debug-console test runner."""
from __future__ import annotations


def test_test_runner_run_and_history(api):
    client, engine = api.client, api.engine
    # run a known fast test via the runner
    r = client.post("/api/v1/testing/run", json={"test_id": "tests/test_core_methods.py::test_base64"})
    assert r.status_code == 202
    run = r.json()["data"]
    assert run["status"] == "passed"
    assert run["run_id"].startswith("testrun_")
    # history lists the run
    r = client.get("/api/v1/testing/runs", params={"test_id": "tests/test_core_methods.py::test_base64"})
    items = r.json()["data"]["items"]
    assert any(i["run_id"] == run["run_id"] for i in items)
    # get single run
    r = client.get(f"/api/v1/testing/runs/{run['run_id']}")
    assert r.json()["data"]["status"] == "passed"


def test_test_runner_discover(api):
    client, engine = api.client, api.engine
    r = client.get("/api/v1/testing/tests")
    assert r.status_code == 200
    items = r.json()["data"]["items"]
    assert items, "expected discovered tests"
    assert all("test_id" in i and "file_path" in i and "test_name" in i for i in items)
    # a known test should be present
    ids = {i["test_id"] for i in items}
    assert "tests/test_core_methods.py::test_base64" in ids
