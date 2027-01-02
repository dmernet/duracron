"""Exercise existing HTTP contracts with disposable, local SQLite files only."""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, os.environ.get("DURACRON_ROOT", str(ROOT.parent / "duracron")))
with tempfile.TemporaryDirectory(prefix="dc20-") as tmp:
    for key in list(os.environ):
        if key.startswith("ENGINE_"):
            del os.environ[key]
    os.environ.update(ENGINE_DATA_DIR=tmp, ENGINE_PLUGIN_DIR=tmp + "/plugins",
                      ENGINE_ADMIN_TOKEN="fixture", ENGINE_DEBUG_DB_API="true",
                      ENGINE_DEBUG_DB_WRITE="true", ENGINE_LOG_LEVEL="WARNING")
    from app.main import app
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        assert client.get("/tasks").status_code == 401
        client.headers["Authorization"] = "Bearer fixture"

        def send(method, path, payload=None):
            response = client.request(method, path, json=payload)
            assert response.is_success, (path, response.text)
            return response.json()["data"]

        task = json.loads((ROOT / "examples/tasks/loop_items.json").read_text())
        send("POST", "/tasks", task)
        path = "/tasks/loop_items/versions/1.0.0"
        detail = send("GET", path)
        assert detail["status"] == "draft"
        print("Server normalized definition:", detail["definition"] != task)
        send("PUT", path, detail["definition"])
        send("POST", path + "/publish", {})
        run = send("POST", path + "/run", {"input": {"items": [{"value": 1}, {"value": 2}]}})
        rid = run.get("run", run)["run_id"]
        for suffix in ("", "/nodes?page=1&page_size=100", "/events?page=1&page_size=100"):
            send("GET", "/runs/" + rid + suffix)
        print("PASS draft, publish, Run, attempts and events")
        edit = "/debug/db/business/edit"
        base = {"db": "business", "table": "items"}
        send("POST", edit, dict(base, action="create", columns=[{"name": "qty", "type": "INTEGER"}]))
        send("POST", edit, dict(base, action="insert", values={"qty": "9"}))
        data = send("GET", "/debug/db/tables/items?db=business")
        update = dict(base, action="update", values={"qty": "4"}, **data["edits"][0])
        send("POST", edit, update)
        assert client.post(edit, json=update).status_code == 409
        assert not send("GET", "/debug/db/tables?db=engine")["editable"]
        print("PASS business edits, conflict and Engine read-only flag")
