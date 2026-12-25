import json
import sqlite3
from datetime import datetime
from decimal import Decimal

import pytest

from app.core.errors import EngineError
from app.functions.builtin import NAMES, SIGNATURES
from app.functions.language import Evaluation
from app.functions.registry import missing_fields, validate_exports
from app.task_engine.schema import validate_schema
from scripts.review23_catalog import scan


def test_examples(client):
    rows = client.get("/api/v1/functions?page_size=100").json()["data"]["items"]
    assert {r["function_id"] for r in rows} == NAMES == SIGNATURES.keys()
    for r in rows:
        name = r["function_id"]
        assert r["descriptor_complete"] and not r["missing_fields"]
        for ex in r["examples"]:
            args = [
                datetime.fromisoformat(a)
                if p["schema"].get("format") == "date-time"
                else a
                for p, a in zip(r["parameters"], ex["args"])
            ]
            ev = Evaluation({}, 0)
            result = (
                ev.call(name, args)
                if name != "value.coalesce"
                else ev.render("${value.coalesce(null, 2)}", {})
            )
            if isinstance(result, datetime):
                result = result.isoformat()
            if isinstance(result, Decimal):
                result = str(result)
            assert result == ex["result"], name
            assert not validate_schema(r["return_schema"], result), name


@pytest.mark.parametrize("field", ["parameters", "return_schema", "errors", "examples"])
def test_missing(field):
    f = {
        "function_id": "demo.test",
        "version": "1.0.0",
        "entrypoint": "demo:test",
        "parameters": [],
        "return_schema": {"type": "string"},
        "errors": [],
        "examples": [{"args": [], "result": "x"}],
    }
    del f[field]
    assert missing_fields(f) == [field]
    with pytest.raises(EngineError):
        validate_exports({"functions": [f]}, bool)


def test_bad_fields():
    f = {
        "parameters": [{"name": "a", "schema": {"type": "integer"}, "default": False}],
        "return_schema": {"type": "string"},
        "errors": ["X", "X"],
        "examples": [{"args": ["a"], "result": 1}],
    }
    assert missing_fields(f) == ["parameters", "errors", "examples"]
    f["parameters"][0]["default"] = 1
    f["examples"][0]["result"] = "x"
    assert missing_fields(f) == ["errors", "examples"]


def test_legacy_scan(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as c:
        c.execute(
            "CREATE TABLE plugin_versions(plugin_id,version,status,manifest_json)"
        )
        assert scan(path) == []
        c.execute(
            "INSERT INTO plugin_versions VALUES ('demo','1','disabled',?)",
            (
                json.dumps(
                    {
                        "functions": [
                            {
                                "function_id": "demo.f",
                                "version": "1",
                                "parameters": [],
                                "return_schema": {},
                            }
                        ]
                    }
                ),
            ),
        )
    assert scan(path) == [
        {
            "provider_id": "demo",
            "provider_version": "1",
            "function_id": "demo.f",
            "version": "1",
            "missing_fields": ["errors", "examples"],
        }
    ]


def test_legacy_restarts(settings):
    from fastapi.testclient import TestClient
    from support import poll_run, publish, simple_log_task, start_run, upload_plugin
    from test_review22_functions import function_plugin

    from app.main import create_app

    with TestClient(create_app(settings)) as client:
        package = function_plugin(
            "legacy", "legacy.echo", "def run():\n    return 'ok'\n"
        )
        upload_plugin(client, package).raise_for_status()
        client.post("/plugins/legacy/versions/1.0.0/enable").raise_for_status()
        task = simple_log_task(
            "legacy_task",
            settings={
                "expression_language": "dc1",
                "function_versions": {"legacy.echo": "1.0.0"},
            },
        )
        task["nodes"][1]["config"]["inputs"] = {"message": "${legacy.echo()}"}
        publish(client, task)
        with client.app.state.engine.db.transaction() as c:
            m = json.loads(
                c.exec_driver_sql(
                    "SELECT manifest_json FROM plugin_versions WHERE plugin_id='legacy'"
                ).scalar_one()
            )
            for key in ("errors", "examples"):
                del m["functions"][0][key]
            c.exec_driver_sql(
                "UPDATE plugin_versions SET manifest_json=? WHERE plugin_id='legacy'",
                (json.dumps(m),),
            )
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            rows = client.get("/api/v1/functions?page_size=100").json()["data"]["items"]
            legacy = next(r for r in rows if r["function_id"] == "legacy.echo")
            assert (
                legacy["missing_fields"] == ["errors", "examples"]
                and not legacy["descriptor_complete"]
            )
            assert "examples" not in legacy
            rid = start_run(client, "legacy_task")["run"]["run_id"]
            assert poll_run(client, rid)["status"] == "success"
            assert (
                scan(settings.engine_db_path)[0]["missing_fields"]
                == legacy["missing_fields"]
            )


def test_rejected_package(client):
    import io
    import zipfile
    from pathlib import Path

    from support import upload_plugin, zip_bytes
    from test_review22_functions import function_plugin

    engine = client.app.state.engine
    with zipfile.ZipFile(
        io.BytesIO(function_plugin("invalid", "invalid.fn", "raise Exception"))
    ) as z:
        files = {k: z.read(k) for k in z.namelist()}
    original = json.loads(files["manifest.json"])
    for key in ("errors", "examples", "parameters", "return_schema"):
        m = json.loads(json.dumps(original))
        del m["functions"][0][key]
        r = upload_plugin(client, zip_bytes({**files, "manifest.json": json.dumps(m)}))
        assert r.json()["error"]["code"] == "PLUGIN_MANIFEST_INVALID"
    with engine.db.read() as c:
        assert not c.exec_driver_sql("SELECT * FROM plugin_versions").first()
    assert not any(p.is_file() for p in Path(engine.settings.plugin_dir).rglob("*"))
