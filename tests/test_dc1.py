import json
from pathlib import Path
from datetime import datetime, timezone
import pytest
from app.functions.language import Evaluation
from app.core.errors import EngineError
from support import publish, start_run, poll_run


def test_expressions():
    e = Evaluation({}, datetime(2024, 3, 1, tzinfo=timezone.utc).timestamp())
    root = {"input": {"name": " HELLO ", "id": 4}}
    assert e.render("${input.name.trim().toLowerCase()}", root) == "hello"
    assert e.render("${input.user?.phone ?? 'none'}", root) == "none"
    assert e.render("${input.id === 4 ? 10 : 1/0}", root) == 10
    assert e.render("${'😀'.length}", root) == 2
    assert e.render("${now().add(-1,'day').format('YYYY-MM-DD')}", root) == "2024-02-29"
    assert e.render("${{id:input.id,items:array.range(0,3).chunk(2)}}", root) == {
        "id": 4,
        "items": [[0, 1], [2]],
    }
    assert e.render("${object.mapFields(input,{code:{paths:['key','id']}})}", root) == {"code": 4}
    for bad in (
        "input.__proto__",
        "unknown()",
        "input.id == 4",
        "array.range(0,10000000)",
        "input.name.length()",
    ):
        with pytest.raises(EngineError):
            e.render("${" + bad + "}", root)


@pytest.mark.parametrize(
    "mode,source,count", [("while", 0, 0), ("while", 3, 3), ("do_while", 0, 1), ("while", 11, None)]
)
def test_dc_loop(client, mode, source, count):
    task = json.loads((Path(__file__).parents[1] / "docs/examples/dc1-loop.json").read_text())
    task["nodes"][1]["config"]["mode"] = mode
    publish(client, task)
    r = poll_run(client, start_run(client, "dc1_loop", input_data={"count": source})["run"]["run_id"])
    if count is None:
        assert r["error"]["code"] == "LOOP_LIMIT_EXCEEDED"
    else:
        assert r["status"] == "success", r
        assert r["output"]["result"]["count"] == count
        assert r["output"]["result"]["state"]["total"] == source * (source + 1) // 2


def test_function_plugin(client):
    from support import upload_plugin, zip_bytes

    f = dict(
        function_id="reports.normalize",
        version="1.0.0",
        entrypoint="functions:normalize",
        parameters=[dict(name="value", schema={"type": "string"})],
        errors=[], examples=[dict(args=["ok"], result="ok")], return_schema={"type": "string"},
    )
    manifest = dict(
        manifest_version=2,
        name="Report tools",
        plugin_id="reports",
        version="1.0.0",
        engine_api_version="^1.0",
        functions=[f],
    )
    r = upload_plugin(
        client,
        zip_bytes(
            {
                "manifest.json": json.dumps(manifest),
                "__init__.py": "",
                "functions.py": "def normalize(value): return value.strip().upper()",
            }
        ),
    )
    assert r.status_code == 201, r.text
    r = client.post("/plugins/reports/versions/1.0.0/enable")
    assert r.status_code == 200, r.text
    assert (
        client.get("/api/v1/functions/reports.normalize/versions/1.0.0").json()["data"]["status"]
        == "available"
    )
    task = json.loads((Path(__file__).parents[1] / "docs/examples/dc1-loop.json").read_text())
    task["nodes"][-1]["config"]["output_mapping"]["id"] = "${reports.normalize(input.label)}"
    publish(client, task)
    r = poll_run(
        client, start_run(client, "dc1_loop", input_data={"count": 2, "label": " alpha "})["run"]["run_id"]
    )
    assert r["output"]["id"] == "ALPHA", r
    exported = client.get("/tasks/dc1_loop/versions/1.0.0/export?include_functions=true").json()["data"]
    assert exported["functions"]["reports.normalize"]["provider_id"] == "reports"
    assert exported["functions"]["date.add"]["version"] == "1.0.0"
    assert exported["definition"] == task
    usages = client.get("/api/v1/functions/reports.normalize/versions/1.0.0/usages")
    assert usages.json()["data"]["items"][0]["task_id"] == "dc1_loop"


def test_break_preserves_previous_state(client):
    task = json.loads((Path(__file__).parents[1] / "docs/examples/dc1-loop.json").read_text())
    task["edges"][2]["target_port"] = "break"
    publish(client, task)
    r = poll_run(client, start_run(client, "dc1_loop", input_data={"count": 3})["run"]["run_id"])
    result = r["output"]["result"]
    assert result["count"] == 3 and result["exit_reason"] == "break"
    assert result["state"] == {"remaining": 1, "total": 5}


def test_preview(client):
    from app.functions.builtin import SIGNATURES, NAMES
    from app.functions.registry import calls

    assert set(SIGNATURES) == NAMES
    body = dict(
        expression="${now().startOf('month').add(-1,'month').format('YYYY-MM-DD')}",
        input={},
        instant="2024-03-01T00:00:00+08:00",
        timezone="Asia/Shanghai",
    )
    assert len(list(calls(body))) == 4
    url = "/api/v1/functions/preview"
    assert client.post(url, json=body).json()["data"]["value"] == "2024-02-01"
    for bad in ("reports.normalize('id')", "date.now(1)", "input.secret"):
        assert client.post(url, json=dict(body, expression="${" + bad + "}")).status_code in (400, 422)
