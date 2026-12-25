import pytest
from support import http_trigger_task, publish, create_route


@pytest.mark.parametrize(
    "config,status,payload",
    [
        (dict(body_mode="text", body="cafe\u0301"), 200, "cafe\u0301".encode()),
        (dict(body_mode="binary", body="AP8=", encoding="base64"), 200, b"\x00\xff"),
        (dict(body_mode="empty"), 204, b""),
        (dict(body_mode="redirect", location="/next"), 303, b""),
        (dict(body_mode="json", body={"ok": True}), 200, b'{"ok": true}'),
    ],
)
def test_finite_modes(client, config, status, payload):
    task = http_trigger_task("finite")
    task["nodes"][1]["config"] = config
    publish(client, task)
    create_route(client, "finite", "finite")
    for _ in range(2):
        response = client.post(
            "/webhooks/finite",
            headers={"Idempotency-Key": "one"},
            follow_redirects=False,
        )
        assert response.status_code == status, response.text
        assert response.content == payload
        if status == 303:
            assert response.headers["location"] == "/next"


def test_custom_success(client):
    publish(client, http_trigger_task("finite", with_response=False))
    create_route(
        client,
        "finite",
        "finite",
        config={
            "default_responses": {
                "success": {"body_mode": "text", "status_code": 202, "body": "accepted"}
            }
        },
    )
    result = client.post("/webhooks/finite")
    assert result.status_code == 202 and result.content == b"accepted"


def test_asset_scope(client):
    import json
    from support import kit_files, upload_plugin, zip_bytes

    files = kit_files()
    manifest = json.loads(files["manifest.json"])
    manifest["public_assets"] = ["img/a.png"]
    files["manifest.json"] = json.dumps(manifest)
    files["public/img/a.png"] = b"image"
    files["public/img/private.png"] = b"private"
    r = upload_plugin(client, zip_bytes(files))
    assert r.status_code == 201, r.text
    url = "/assets/testkit/1.0.0/img/a.png"
    assert client.get(url).status_code == 404
    assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
    r = client.get(url)
    assert r.content == b"image", r.text
    assert client.head(url).content == b""
    assert client.get(url.replace("a.png", "private.png")).status_code == 404
    headers = {"If-None-Match": r.headers["etag"]}
    assert client.get(url, headers=headers).status_code == 304
    client.post("/plugins/testkit/versions/1.0.0/disable")
    assert client.get(url, headers=headers).status_code == 404


@pytest.mark.parametrize("mode", ["stream", "sse", "page"])
def test_response_kit(client, mode):
    from pathlib import Path
    import json
    from support import upload_plugin

    root = Path(__file__).resolve().parents[1] / "docs/examples/response-kit"
    result = upload_plugin(client, (root / "response_kit.zip").read_bytes())
    assert result.status_code == 201, result.text
    r = client.post("/plugins/response_kit/versions/1.1.0/enable")
    assert r.status_code == 200, r.text
    publish(client, json.loads((root / (mode + ".json")).read_text()))
    if mode == "page":
        client.app.state.engine.settings.public_base_url = "https://public.example.org"
    r = client.post(
        "/routes", json=json.loads((root / (mode + ".route.json")).read_text())
    )
    assert r.status_code == 201, r.text
    url = "/webhooks/demo/" + mode
    if mode == "page":
        r = client.get(url)
        assert (
            "https://public.example.org/assets/response_kit/1.1.0/mark.png" in r.text
        ), r.text
        return
    r = client.post(url, headers={"Idempotency-Key": "demo"})
    assert r.status_code == 200, r.text
    if mode == "stream":
        assert r.content == b"Hello world"
    else:
        assert r.text.count("event: delta") == 3 and "event: done" in r.text, r.text
        path = "/webhook-streams/" + r.headers["X-DuraCron-Stream-ID"]
        assert client.get(path).status_code == 404
        h = {
            "X-DuraCron-Resume-Token": r.headers["X-DuraCron-Resume-Token"],
            "Last-Event-ID": "2",
        }
        resume = client.get(path, headers=h)
        assert "id: 3" in resume.text and "id: 2" not in resume.text
        h["Last-Event-ID"] = "4"
        assert client.get(path, headers=h).status_code == 204
    assert client.post(url, headers={"Idempotency-Key": "demo"}).status_code == 409


def test_outbound_transfer(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from types import SimpleNamespace
    from conftest import build_settings
    from app.methods.builtin.outbound import Outbound
    from app.methods.base import MethodBusinessError

    source = tmp_path / "file"
    source.write_bytes(b"data\x00")
    seen = []

    def server(request):
        seen.append(request.read())
        if request.url.path == "/jump":
            return httpx.Response(302, headers={"Location": "https://other.invalid"})
        return httpx.Response(200, content=b"\xff")

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: factory(transport=httpx.MockTransport(server), **kw),
    )
    ctx = SimpleNamespace(
        idempotency_key=None,
        raise_if_cancelled=lambda: None,
        open_artifact_reader=lambda key: source.open("rb"),
    )
    method = Outbound(build_settings(str(tmp_path)), 30)

    def send(path="/", **kwargs):
        return asyncio.run(
            method.execute(
                ctx,
                dict(
                    url="https://test.invalid" + path, response_mode="base64", **kwargs
                ),
            )
        )

    assert (
        send(
            method="POST",
            body_mode="multipart",
            body=[dict(name="file", artifact_id="a")],
        )["body"]
        == "/w=="
    )
    assert source.read_bytes() in seen[-1]
    send(method="POST", body_mode="artifact", body="a")
    assert seen[-1] == source.read_bytes()
    send(method="POST", body_mode="form", body=[["x", "1"], ["x", "2"]])
    assert seen[-1] == b"x=1&x=2"
    with pytest.raises(MethodBusinessError):
        send("/jump", redirects="same_origin")
    assert len(seen) == 4


def test_run_files(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.methods.builtin import files
    from app.methods.base import MethodBusinessError

    monkeypatch.setattr(files, "_run_dir", lambda *args: tmp_path)

    def run(op, **args):
        return files.FileAction(None, op).run(
            SimpleNamespace(raise_if_cancelled=lambda: None), args
        )

    (tmp_path / "a").write_bytes(b"demo")
    run("copy", source="a", destination="b")
    run("move", source="b", destination="c")
    assert run("info", path="c")["size_bytes"] == 4
    assert run("list", limit=1)["next_after"] == "a"
    assert run("delete", path="a")["deleted"]
    assert not run("exists", path="a")["exists"]
    (tmp_path / "bad").symlink_to(tmp_path / "c")
    for name in ("bad", "../c"):
        with pytest.raises(MethodBusinessError):
            run("info", path=name)


def test_report(client):
    import json
    from pathlib import Path
    from support import upload_plugin

    root = Path(__file__).resolve().parents[1] / "docs/examples/response-kit"
    upload_plugin(client, (root / "response_kit.zip").read_bytes()).raise_for_status()
    base = "/plugins/response_kit/versions/1.1.0"
    client.post(base + "/enable").raise_for_status()
    resources = "/api/v1" + base + "/resources/"
    data = client.post(resources + "preview", json={}).json()["data"]
    client.post(
        resources + "apply", json={"plan_id": data["plan_id"]}
    ).raise_for_status()
    client.app.state.engine.settings.public_base_url = (
        "https://public.example.org/automation"
    )
    publish(client, json.loads((root / "report.json").read_text()))
    client.post(
        "/routes", json=json.loads((root / "report.route.json").read_text())
    ).raise_for_status()
    result = client.get("/webhooks/demo/report")
    assert "Orders &amp; returns" in result.text, result.text
    assert "/automation/assets/response_kit/1.1.0/mark.png" in result.text


def test_artifact_delivery(client):
    from support import method_node

    save = method_node(
        "save",
        "core.file_write",
        inputs={"path": "a.txt", "content": "delivered", "store_artifact": True},
    )
    task = http_trigger_task("download", before=[save])
    task["nodes"][2]["config"] = {
        "body_mode": "artifact",
        "body": {"$ref": "nodes.save.output.artifact.artifact_id"},
    }
    publish(client, task)
    create_route(client, "download", "download")
    for _ in range(2):
        result = client.post("/webhooks/download", headers={"Idempotency-Key": "test"})
        assert result.content == b"delivered", result.text
        assert "a.txt" in result.headers["content-disposition"]


@pytest.mark.parametrize(
    "config",
    [
        {"body_mode": "binary", "body": "??", "encoding": "base64"},
        {"body_mode": "redirect", "location": "https://attacker.invalid/"},
        {"body_mode": "text", "body": "x", "headers": {"X-Test": "a\r\nb"}},
        {
            "body_mode": "text",
            "body": "x",
            "headers": {"Content-Type": "text/plain; charset=utf-16"},
        },
        {"body_mode": "unknown"},
    ],
)
def test_invalid_response_literals(client, config):
    task = http_trigger_task("invalid")
    task["nodes"][1]["config"] = config
    response = client.post("/tasks", json=task)
    if response.status_code == 201:
        response = client.post("/tasks/invalid/versions/1.0.0/publish")
    assert response.status_code in (400, 422), response.text


def test_artifact_attempt_scope(client):
    from app.artifacts import AttemptArtifacts
    from app.methods.base import MethodCancelled
    from app.core.errors import EngineError

    service = client.app.state.engine.artifact_service
    meta = service.store("large.bin", b"x" * 70000, run_id="one")
    cancelled = False
    handles = AttemptArtifacts(service, "one", "upload", lambda: cancelled)
    reader = handles.reader(meta["artifact_id"])
    assert len(reader.read(-1)) == 65536
    with pytest.raises(EngineError):
        AttemptArtifacts(service, "two", "upload", lambda: False).reader(
            meta["artifact_id"]
        )
    stage = handles.stage("pending", "text/plain")
    stage.write(b"partial")
    cancelled = True
    with pytest.raises(MethodCancelled):
        stage.finish()
    handles.close()
    cancelled = False
    with pytest.raises(MethodCancelled):
        reader.read()
    with pytest.raises(MethodCancelled):
        handles.reader(meta["artifact_id"])


@pytest.mark.parametrize("upgrade", [False, True])
def test_response_kit_templates(client, upgrade):
    import json
    import sqlite3
    from pathlib import Path
    from zipfile import ZipFile
    from support import upload_plugin, zip_bytes

    kit = Path("docs/examples/response-kit")
    with ZipFile(kit / "response_kit.zip") as z:
        members = {n: z.read(n) for n in z.namelist()}
    assert members == {
        p.relative_to(kit / "plugin").as_posix(): p.read_bytes()
        for p in (kit / "plugin").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    if upgrade:
        legacy = json.loads(members["manifest.json"])
        legacy["version"] = "1.0.0"
        legacy["methods"].pop()
        for method in legacy["methods"]:
            method["version"] = "1.0.0"
        for group in legacy["resources"].values():
            group.pop()
        upload_plugin(
            client, zip_bytes({**members, "manifest.json": json.dumps(legacy)})
        ).raise_for_status()
        client.post("/plugins/response_kit/versions/1.0.0/enable").raise_for_status()
    upload_plugin(client, (kit / "response_kit.zip").read_bytes()).raise_for_status()
    base = "/plugins/response_kit/versions/1.1.0"
    client.post(base + "/enable").raise_for_status()
    resources = "/api/v1" + base + "/resources/"
    plan = client.post(resources + "preview", json={}).json()["data"]
    client.post(
        resources + "apply", json={"plan_id": plan["plan_id"]}
    ).raise_for_status()
    settings = client.app.state.engine.settings
    settings.public_base_url = "https://public.example.org/automation"
    for mode in ("page", "report"):
        publish(client, json.loads((kit / (mode + ".json")).read_text()))
        client.post(
            "/routes", json=json.loads((kit / (mode + ".route.json")).read_text())
        ).raise_for_status()
    page = client.get("/webhooks/demo/page", headers={"X-Account": "private-canary"})
    assert page.status_code == 200 and b"private-canary" not in page.content

    def report():
        return client.get("/webhooks/demo/report")

    with sqlite3.connect(settings.business_db_path) as db:
        assert (
            db.execute("SELECT body FROM demo_templates WHERE id=1")
            .fetchone()[0]
            .encode()
            == members["templates/result.html"]
        )
        db.execute("UPDATE demo_pages SET title='Ready'")
        db.commit()
        r = report()
        assert (
            r.status_code == 200
            and r.headers["content-type"] == page.headers["content-type"]
        )
        assert page.content == r.content
        db.execute("UPDATE demo_templates SET body='marker'||body")
        db.commit()
        assert report().content == b"marker" + page.content
        db.execute("DELETE FROM demo_templates")
        db.commit()
        assert report().content == page.content
        db.execute("DROP TABLE demo_templates")
        db.commit()
        assert report().status_code >= 400


def test_template_rejection():
    from pathlib import Path
    from types import SimpleNamespace
    from runpy import run_path

    demo = run_path("docs/examples/response-kit/plugin/demo.py")
    context = SimpleNamespace(assets=SimpleNamespace(url=lambda path: path + '"?x=&'))
    inputs = {"title": "<script>'&"}
    row = demo["render_row"]
    expected = demo["render"](context, inputs)
    assert (
        "&lt;script&gt;&#x27;&amp;" in expected["html"]
        and "&quot;?x=&amp;" in expected["html"]
    )
    template = demo["private_template"]()
    assert row(context, dict(inputs, template_rows=[{"body": template}])) == expected
    for bad in [None, {}, [{}], [{"body": None}], [1]] + [
        [{"body": template.replace("{css}", field)}]
        for field in ("", "{css:}", "{css!r}", "{user}", "{css.x}", "{")
    ]:
        with pytest.raises(ValueError):
            row(context, dict(inputs, template_rows=bad))
