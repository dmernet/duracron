"""Business plan simulation bounds for review 22 (P8)."""
from __future__ import annotations

import json
import os
import tempfile

from tests.support import kit_files, upload_plugin, zip_bytes


def _bundle(rows=None, version="1.0.0"):
    files = kit_files(version=version)
    manifest = json.loads(files["manifest.json"])
    for method in manifest.get("methods", []):
        method["version"] = version
    for method in manifest.get("functions", []):
        method["version"] = version
    resources = {"schemas": ["resources/schemas/orders.json"]}
    files["resources/schemas/orders.json"] = json.dumps(dict(
        key="orders", table="orders", revision=1,
        columns=[dict(name="id", type="integer", primary=True), dict(name="label", type="text")],
    ))
    if rows is not None:
        resources["seeds"] = ["resources/seeds/test.json"]
        files["resources/seeds/test.json"] = json.dumps(
            dict(key="test", schema="orders", match=["id"], rows=rows))
    manifest["resources"] = resources
    files["manifest.json"] = json.dumps(manifest)
    return zip_bytes(files)


def _spy_tempfile(monkeypatch):
    created = []
    original = tempfile.mkstemp

    def spy(*args, **kwargs):
        fd, path = original(*args, **kwargs)
        created.append(path)
        return fd, path

    monkeypatch.setattr(tempfile, "mkstemp", spy)
    return created


def test_schema_only_preview_does_not_copy_rows_or_use_temp_store(api, monkeypatch):
    created = _spy_tempfile(monkeypatch)
    api.engine.business.plan_temp_bytes = 0
    upload = upload_plugin(api.client, _bundle(None))
    assert upload.status_code == 201, upload.text
    url = "/api/v1/plugins/testkit/versions/1.0.0/resources/"
    result = api.client.post(url + "preview", json={})
    assert result.status_code == 200, result.text
    items = result.json()["data"]["items"]
    assert [(item["kind"], item["action"]) for item in items] == [("schema", "create")]
    assert created == []


def test_data_dependent_preview_enforces_budget_and_cleans_up(api, monkeypatch):
    import sqlite3

    created = _spy_tempfile(monkeypatch)
    upload = upload_plugin(api.client, _bundle(None, version="1.0.0"))
    assert upload.status_code == 201, upload.text
    url = "/api/v1/plugins/testkit/versions/1.0.0/resources/"
    plan = api.client.post(url + "preview", json={}).json()["data"]["plan_id"]
    applied = api.client.post(url + "apply", json={"plan_id": plan})
    assert applied.status_code == 201, applied.text
    conn = sqlite3.connect(api.engine.business.path)
    try:
        conn.executemany(
            "INSERT INTO orders(id,label) VALUES (?,?)",
            [(i, "x" * 40) for i in range(10)],
        )
        conn.commit()
    finally:
        conn.close()
    created.clear()
    rows = [dict(id=100, label="new")]
    upload = upload_plugin(api.client, _bundle(rows, version="2.0.0"))
    assert upload.status_code == 201, upload.text
    url2 = "/api/v1/plugins/testkit/versions/2.0.0/resources/"
    api.engine.business.plan_temp_bytes = 100
    result = api.client.post(url2 + "preview", json={})
    assert result.status_code == 200, result.text
    items = result.json()["data"]["items"]
    assert any(
        item["action"] == "conflict" and "temporary storage" in item["reason"] for item in items
    ), items
    assert created and all(not os.path.exists(path) for path in created)


def test_data_dependent_preview_within_budget_cleans_temp_file(api, monkeypatch):
    created = _spy_tempfile(monkeypatch)
    rows = [dict(id=i, label="ok") for i in range(5)]
    upload = upload_plugin(api.client, _bundle(rows))
    assert upload.status_code == 201, upload.text
    url = "/api/v1/plugins/testkit/versions/1.0.0/resources/"
    api.engine.business.plan_temp_bytes = 4096
    result = api.client.post(url + "preview", json={})
    assert result.status_code == 200, result.text
    summary = result.json()["data"]["summary"]
    assert summary["create"] == 2
    assert created and all(not os.path.exists(path) for path in created)


def test_duplicate_selected_key_in_final_rows_rejected(api):
    rows = [dict(id=1, label="a"), dict(id=2, label="b"), dict(id=1, label="c")]
    upload = upload_plugin(api.client, _bundle(rows))
    assert upload.status_code == 201, upload.text
    url = "/api/v1/plugins/testkit/versions/1.0.0/resources/"
    result = api.client.post(url + "preview", json={})
    assert result.status_code == 422, result.text
    assert result.json()["error"]["code"] == "BUNDLE_MANIFEST_INVALID"
