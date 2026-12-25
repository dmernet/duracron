"""Tests for document 16: capability bundle plugin packaging."""

from __future__ import annotations

import json
import pytest

from tests.support import kit_files, upload_plugin, zip_bytes


def _bundle_zip():
    manifest = {
        "plugin_id": "bundlepkg",
        "name": "Bundle Package",
        "version": "1.0.0",
        "description": "test bundle",
        "engine_api_version": "^1.0",
        "entrypoint": "__init__.py",
        "methods": [
            {
                "method_id": "bundlepkg.noop",
                "name": "noop",
                "version": "1.0.0",
                "entrypoint": "methods.echo:echo",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "timeout": 10,
                "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
                "idempotency": "none",
                "side_effect": False,
            },
        ],
        "resources": {
            "tasks": ["resources/tasks/hello.json"],
        },
    }
    task = {
        "task_id": "bundlepkg.hello",
        "name": "Bundle Hello",
        "version": "1.0.0",
        "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            {
                "node_id": "log1",
                "node_type": "method",
                "config": {"method_id": "bundlepkg.noop", "method_version": "1.0.0", "inputs": {}},
            },
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "log1"}, {"source": "log1", "target": "end"}],
    }
    files = {
        "manifest.json": json.dumps(manifest, ensure_ascii=False),
        "__init__.py": '"""bundlepkg"""\n',
        "methods/__init__.py": "",
        "methods/echo.py": 'def echo(context, inputs):\n    return {"ok": True}\n',
        "requirements.txt": "# stdlib only\n",
        "resources/tasks/hello.json": json.dumps(task, ensure_ascii=False),
    }
    return zip_bytes(files, top="bundlepkg_plugin")


def test_bundle_upload_preview_apply(client):
    data = _bundle_zip()
    r = upload_plugin(client, data)
    assert r.status_code == 201, r.text
    # declared resources
    r = client.get("/api/v1/plugins/bundlepkg/versions/1.0.0/resources")
    assert r.status_code == 200
    declared = r.json()["data"]["declared"]
    assert declared["tasks"] == ["resources/tasks/hello.json"]
    assert r.json()["data"]["counts"]["tasks"] == 1
    # preview
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/preview", json={})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["summary"]["create"] == 1
    assert data["items"][0]["action"] == "create"
    assert data["items"][0]["kind"] == "task"
    assert data["items"][0]["key"] == "bundlepkg.hello@1.0.0"
    # apply
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/apply", json={})
    assert r.status_code == 201, r.text
    # task created as draft
    r = client.get("/api/v1/tasks/bundlepkg.hello/versions/1.0.0")
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "draft"
    # re-apply is a no-op (all skip)
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/apply", json={})
    assert r.status_code == 200
    assert r.json()["data"]["summary"]["unchanged"] == 1


def test_bundle_invalid_manifest_rejected(client):
    manifest = {
        "plugin_id": "badbundle",
        "name": "Bad",
        "version": "1.0.0",
        "engine_api_version": "^1.0",
        "entrypoint": "__init__.py",
        "methods": [
            {
                "method_id": "badbundle.m",
                "version": "1.0.0",
                "entrypoint": "methods.m:f",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
            }
        ],
        "resources": {"tasks": ["resources/tasks/not_a_real_file.json"]},
    }
    files = {
        "manifest.json": json.dumps(manifest),
        "__init__.py": "",
        "methods/__init__.py": "",
        "methods/m.py": "def f(c, i): return {}\n",
    }
    r = upload_plugin(client, zip_bytes(files, top="bad"))
    assert r.status_code == 422


@pytest.mark.parametrize("interrupt", [False, True])
def test_business_plan(client, monkeypatch, interrupt):
    files = kit_files()
    man = json.loads(files["manifest.json"])
    man["resources"] = {"schemas": ["resources/schemas/orders.json"], "seeds": ["resources/seeds/test.json"]}
    files["manifest.json"] = json.dumps(man)
    files["resources/schemas/orders.json"] = json.dumps(
        dict(
            key="orders",
            table="orders",
            revision=1,
            columns=[dict(name="id", type="integer", primary=True), dict(name="label", type="text")],
        )
    )
    files["resources/seeds/test.json"] = json.dumps(
        dict(key="test", schema="orders", match=["id"], rows=[dict(id=1, label="hidden")])
    )
    r = upload_plugin(client, zip_bytes(files))
    assert r.status_code == 201, r.text
    url = "/api/v1/plugins/testkit/versions/1.0.0/resources/"
    r = client.post(url + "preview", json={})
    assert r.status_code == 200 and "hidden" not in r.text, r.text
    plan = {"plan_id": r.json()["data"]["plan_id"]}
    assert client.post(url + "apply", json={}).status_code == 409
    if interrupt:
        coordinator = client.app.state.engine.bundle_service.plans
        with monkeypatch.context() as patch:

            def fail(*args):
                raise RuntimeError("simulated interruption after business commit")

            patch.setattr(coordinator, "finalize", fail)
            interrupted = client.post(url + "apply", json=plan)
            assert interrupted.status_code == 503, interrupted.text
            assert client.app.state.engine.business.query("SELECT count(*) AS n FROM orders")["rows"] == [
                {"n": 1}
            ]
    first = client.post(url + "apply", json=plan)
    assert first.status_code == 201, first.text
    assert client.post(url + "apply", json=plan).json()["data"] == first.json()["data"]
    assert client.app.state.engine.business.query("SELECT * FROM orders")["rows"] == [
        {"id": 1, "label": "hidden"}
    ]
    r = client.post(url + "preview", json={})
    assert r.json()["data"]["summary"]["unchanged"] == 2


@pytest.mark.parametrize("upgrade", [True, False])
def test_schema_upgrade_and_samples(client, upgrade):
    def install(rev):
        version = f"{rev}.0.0"
        files = kit_files(version=version)
        manifest = json.loads(files["manifest.json"])
        for method in manifest["methods"]:
            method["version"] = version
        resources = manifest["resources"] = {}

        def add(kind, **doc):
            path = f"resources/{kind}/{doc['key']}.json"
            resources[kind] = [path]
            files[path] = json.dumps(doc)

        columns = [dict(name="id", type="integer", primary=True)]
        if rev == 2:
            columns.append(dict(name="label", type="text", default="original"))
            add(
                "migrations",
                **{
                    "key": "labels",
                    "schema": "orders",
                    "from": 1,
                    "to": 2,
                    "operations": [dict(op="add_column", column=columns[-1])],
                },
            )
        add("schemas", key="orders", table="orders", revision=rev, columns=columns)
        add("seeds", key="base", schema="orders", match=["id"], rows=[dict(id=1)])
        add("samples", key="extra", schema="orders", match=["id"], rows=[dict(id=2)])
        files["manifest.json"] = json.dumps(manifest)
        result = upload_plugin(client, zip_bytes(files))
        assert result.status_code == 201, result.text
        url = f"/api/v1/plugins/testkit/versions/{version}/resources/"
        preview = client.post(url + "preview", json={}).json()["data"]
        plan = preview["plan_id"]
        assert (
            client.post(url + "apply", json=dict(plan_id=plan, include={"samples": True})).status_code == 409
        )
        r = client.post(url + "apply", json=dict(plan_id=plan))
        assert r.status_code == 201, r.text
        return url

    if upgrade:
        install(1)
    url = install(2)
    business = client.app.state.engine.business
    assert business.query("SELECT * FROM orders")["rows"] == [dict(id=1, label="original")]
    opts = {"include": {"samples": True}}
    opts["plan_id"] = client.post(url + "preview", json=opts).json()["data"]["plan_id"]
    r = client.post(url + "apply", json=opts)
    assert r.status_code == 201, r.text
    assert business.query("SELECT id FROM orders ORDER BY id")["rows"] == [dict(id=1), dict(id=2)]
