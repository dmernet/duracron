"""Engine integration tests use local test fixtures only."""
import io
import json
import zipfile
from pathlib import Path

from support import poll_run, publish, start_run, upload_plugin


def test_inventory_plugin_and_tasks(client):
    fixtures = Path(__file__).parent / "fixtures"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in (fixtures / "plugins/inventory_plugin").rglob("*"):
            if path.suffix in {".py", ".json"}:
                archive.write(path, path.relative_to(fixtures / "plugins"))
    content = buffer.getvalue()
    uploaded = upload_plugin(client, content, "inventory_plugin.zip")
    assert uploaded.status_code == 201, uploaded.text
    enabled = client.post("/plugins/inventory/versions/1.0.0/enable")
    assert enabled.status_code == 200, enabled.text

    by_id = {path.stem: json.loads(path.read_text()) for path in (fixtures / "tasks/plugin").glob("*.json")}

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
