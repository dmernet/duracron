"""Tests for the bundled examples catalog, plugin ZIP download and example Tasks."""
from __future__ import annotations

import io
import zipfile

from support import poll_run, publish, start_run, upload_plugin


def test_examples_catalog_lists_plugins_and_tasks(client):
    r = client.get("/api/v1/examples")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    plugins = {p["plugin_id"]: p for p in data["plugins"]}
    assert {"inventory", "duracron.data", "duracron.comms"} <= set(plugins)
    assert "inventory.list" in {m["method_id"] for m in plugins["inventory"]["methods"]}
    assert plugins["inventory"]["filename"] == "inventory_plugin.zip"
    tasks = {t["task_id"]: t for t in data["tasks"]}
    for task_id in ("simple_echo", "loop_items", "inventory_webhook", "inventory_restock", "inventory_low_stock_report"):
        assert task_id in tasks, task_id
        assert tasks[task_id]["definition"]["task_id"] == task_id


def test_example_plugin_zip_downloads_uploads_and_runs_examples(client):
    r = client.get("/api/v1/examples/plugins/inventory/download")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/zip")
    assert "inventory_plugin.zip" in r.headers["content-disposition"]
    content = r.content
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        names = set(zf.namelist())
    assert "inventory_plugin/manifest.json" in names
    assert "inventory_plugin/methods/list_inventory.py" in names
    assert all("__pycache__" not in name and not name.endswith(".pyc") for name in names)

    uploaded = upload_plugin(client, content, "inventory_plugin.zip")
    assert uploaded.status_code == 201, uploaded.text
    enabled = client.post("/plugins/inventory/versions/1.0.0/enable")
    assert enabled.status_code == 200, enabled.text

    catalog = client.get("/api/v1/examples").json()["data"]["tasks"]
    by_id = {t["task_id"]: t["definition"] for t in catalog}

    publish(client, by_id["inventory_restock"])
    run = start_run(client, "inventory_restock", "1.0.0", {"sku": "SKU-004", "delta": 1})["run"]
    finished = poll_run(client, run["run_id"])
    assert finished["status"] == "success", finished
    assert finished["output"]["before"]["sku"] == "SKU-004"
    assert finished["output"]["after"]["applied"] is True
    assert finished["output"]["after"]["quantity"] == finished["output"]["before"]["quantity"] + 1

    publish(client, by_id["inventory_low_stock_report"])
    run = start_run(client, "inventory_low_stock_report", "1.0.0", {})["run"]
    finished = poll_run(client, run["run_id"])
    assert finished["status"] == "success", finished
    report = finished["output"]["report"]
    assert report["low_stock_count"] >= 2
    skus = {item["sku"] for item in report["items"]}
    assert {"SKU-002", "SKU-004"} <= skus
    assert all(item["sku"].startswith("SKU-") for item in report["items"])


def test_example_plugin_download_rejects_unknown_id(client):
    r = client.get("/api/v1/examples/plugins/not_a_plugin/download")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
