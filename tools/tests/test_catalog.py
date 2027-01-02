import json
import zipfile
from pathlib import Path

assets = Path(__file__).resolve().parents[1] / "console/assets/examples"


def test_static_catalog():
    data = json.loads((assets / "catalog.json").read_text())
    for plugin in data["plugins"]:
        with zipfile.ZipFile(assets / plugin["filename"]) as package:
            assert package.testzip() is None
            assert any(name.endswith("/manifest.json") for name in package.namelist())
    plugins = {p["plugin_id"]: p for p in data["plugins"]}
    assert {"inventory", "duracron.data", "duracron.comms"} <= set(plugins)
    assert "inventory.list" in {m["method_id"] for m in plugins["inventory"]["methods"]}
    assert plugins["inventory"]["filename"] == "inventory_plugin.zip"
    tasks = {t["task_id"]: t for t in data["tasks"]}
    for task_id in ("simple_echo", "loop_items", "inventory_webhook", "inventory_restock", "inventory_low_stock_report"):
        assert task_id in tasks, task_id
        assert tasks[task_id]["definition"]["task_id"] == task_id


