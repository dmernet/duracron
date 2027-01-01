"""Plugin Manager & Method Registry tests (spec section 8, 7, 11.4)."""
from __future__ import annotations

import copy
import io
import json
import os
import shutil
import time
import zipfile

from app.plugins.backend import PluginKey, MethodRef
from support import (
    TESTKIT_MANIFEST,
    TESTKIT_METHODS,
    create_route,  # noqa: F401
    edge,
    end_node,
    log_node,
    method_node,
    poll_run,
    publish,
    run_nodes,
    start_node,
    start_run,
    kit_files,
    kit_zip,
    upload_plugin,
    wait_until,
    zip_bytes,
)


def _manifest(**changes) -> dict:
    man = copy.deepcopy(TESTKIT_MANIFEST)
    for k, v in changes.items():
        if v is None:
            man.pop(k, None)
        else:
            man[k] = v
    return man


def _files_for(man: dict) -> dict[str, str]:
    return {
        "manifest.json": json.dumps(man, ensure_ascii=False),
        "__init__.py": "",
        "methods/__init__.py": "",
        "methods/echo.py": TESTKIT_METHODS,
        "requirements.txt": "",
    }


def _namespace_methods(man: dict, prefix: str) -> dict:
    for m in man["methods"]:
        m["method_id"] = prefix + "." + m["method_id"].split(".", 1)[1]
    return man


def _kit_files_ns(plugin_id: str, version: str = "1.0.0") -> dict:
    man = _namespace_methods(_manifest(version=version), plugin_id)
    return kit_files(man, plugin_id=plugin_id, version=version)


def _upload_expect(client, content: bytes, status: int, code: str | None = None) -> dict:
    r = upload_plugin(client, content)
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text}"
    body = r.json()
    if code:
        assert body["error"]["code"] == code, body
    return body


def _enable(client, plugin_id: str = "testkit", version: str = "1.0.0", expect: int = 200) -> dict:
    r = client.post(f"/plugins/{plugin_id}/versions/{version}/enable")
    assert r.status_code == expect, f"enable: {r.status_code} {r.text}"
    return r.json()


# ---------------------------------------------------------------------------
# ZIP validation
# ---------------------------------------------------------------------------
def test_upload_rejects_empty_corrupt_and_unsafe_zips(client):
    _upload_expect(client, b"", 422, "PLUGIN_INVALID_ZIP")
    _upload_expect(client, b"not a zip archive", 422, "PLUGIN_INVALID_ZIP")

    good_files = kit_files()
    # path traversal
    _upload_expect(client, zip_bytes({"../evil.txt": "x", **good_files}, top="pkg"), 422, "PLUGIN_INVALID_ZIP")
    # absolute path
    _upload_expect(client, zip_bytes({"/abs/evil.txt": "x", **good_files}, top=""), 422, "PLUGIN_INVALID_ZIP")

    # symlink entry
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in good_files.items():
            zf.writestr("pkg/" + rel, content)
        zi = zipfile.ZipInfo("pkg/link.py")
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "target")
    _upload_expect(client, buf.getvalue(), 422, "PLUGIN_INVALID_ZIP")

    # duplicate entry
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in good_files.items():
            zf.writestr("pkg/" + rel, content)
        zf.writestr("pkg/manifest.json", "{}")
    _upload_expect(client, buf.getvalue(), 422, "PLUGIN_INVALID_ZIP")

    # directory-only archive
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/", "")
    _upload_expect(client, buf.getvalue(), 422, "PLUGIN_INVALID_ZIP")



def test_upload_rejects_structural_problems(client):
    files = kit_files()
    # missing manifest entirely
    no_manifest = {k: v for k, v in files.items() if k != "manifest.json"}
    _upload_expect(client, zip_bytes(no_manifest, top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")
    # multiple top-level directories without manifest
    _upload_expect(client, zip_bytes({"a/x.txt": "1", "b/y.txt": "2"}, top=""), 422, "PLUGIN_MANIFEST_INVALID")
    # invalid JSON manifest
    bad_json = dict(files)
    bad_json["manifest.json"] = "{not json"
    _upload_expect(client, zip_bytes(bad_json, top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")
    # missing __init__.py
    no_init = {k: v for k, v in files.items() if k != "__init__.py"}
    _upload_expect(client, zip_bytes(no_init, top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")
    # manifest entrypoint file missing
    bad_ep = _manifest(entrypoint="missing_entry.py")
    _upload_expect(client, zip_bytes(_files_for(bad_ep), top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")
    # method module missing
    man = _manifest()
    man["methods"][0]["entrypoint"] = "methods.missing:fn"
    _upload_expect(client, zip_bytes(_files_for(man), top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")


def test_upload_manifest_field_validation(client):
    cases = [
        ("plugin_id", _manifest(plugin_id="bad id!")),
        ("plugin_id", _manifest(plugin_id=None)),
        ("name", _manifest(name="")),
        ("version", _manifest(version="1.0")),
        ("engine_api_version", _manifest(engine_api_version="^2.0")),
        ("engine_api_version", _manifest(engine_api_version="~0.9")),
        ("engine_api_version", _manifest(engine_api_version=">=2.0.0")),
        ("methods", _manifest(methods=[])),
        ("engine_api_version", _manifest(engine_api_version=None)),
    ]
    for field, man in cases:
        body = _upload_expect(client, zip_bytes(_files_for(man), top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")
        assert body["error"]["details"], (field, body)

    def single_method(**changes) -> dict:
        man = _manifest()
        m = dict(man["methods"][0])
        for k, v in changes.items():
            if v is None:
                m.pop(k, None)
            else:
                m[k] = v
        man["methods"] = [m]
        return man

    for changes in [
        {"method_id": "bad method"}, {"method_id": None}, {"version": "bad"},
        {"entrypoint": "no_colon"}, {"entrypoint": "1bad.mod:fn"},
        {"timeout": 0}, {"timeout": -1}, {"retry_policy": {"max_attempts": 0}},
        {"retry_policy": {"delay_seconds": -1}}, {"idempotency": "sometimes"},
        {"side_effect": "yes"}, {"input_schema": "not-object"},
    ]:
        body = _upload_expect(client, zip_bytes(_files_for(single_method(**changes)), top="pkg"),
                              422, "PLUGIN_MANIFEST_INVALID")
        assert body["error"]["details"]

    # duplicate method declaration in one manifest
    dup = _manifest()
    dup["methods"] = [dup["methods"][0], copy.deepcopy(dup["methods"][0])]
    _upload_expect(client, zip_bytes(_files_for(dup), top="pkg"), 422, "PLUGIN_MANIFEST_INVALID")


def test_upload_accepts_supported_layouts_and_api_expressions(client):
    # root layout (manifest.json at ZIP root)
    root_man = _namespace_methods(_manifest(), "rootpkg")
    r = upload_plugin(client, zip_bytes(kit_files(root_man, plugin_id="rootpkg"), top=""))
    assert r.status_code == 201, r.text
    assert r.json()["data"]["plugin_id"] == "rootpkg"

    for i, expr in enumerate(["^1.0", "~1.0", ">=1.0.0", "1.0", "*"]):
        pid = f"compat{i}"
        man = _namespace_methods(_manifest(engine_api_version=expr), pid)
        man["plugin_id"] = pid
        body = _upload_expect(client, zip_bytes(_files_for(man), top="pkg"), 201)
        assert body["data"]["plugin_id"] == pid and body["data"]["status"] == "uploaded"


# ---------------------------------------------------------------------------
# Conflicts / lifecycle
# ---------------------------------------------------------------------------
def test_upload_duplicate_version_and_method_conflicts(client):
    assert upload_plugin(client, kit_zip()).status_code == 201
    _upload_expect(client, kit_zip(), 409, "PLUGIN_VERSION_EXISTS")

    # different plugin id, same method_id + version -> METHOD_CONFLICT
    other = _manifest(plugin_id="other", name="Other", version="1.0.0")
    _upload_expect(client, zip_bytes(_files_for(other), top="pkg"), 409, "METHOD_CONFLICT")

    # same plugin id, second version, different method ids -> allowed
    v2 = _manifest(version="2.0.0")
    for m in v2["methods"]:
        m["method_id"] = "testkit2." + m["method_id"].split(".", 1)[1]
    v2["plugin_id"] = "testkit2"
    assert upload_plugin(client, zip_bytes(_files_for(v2), top="pkg")).status_code == 201

    # conflicting with built-in method core.log@1.0.0
    builtin = _manifest(plugin_id="clash")
    builtin["methods"] = [{
        "method_id": "core.log", "name": "clash", "version": "1.0.0",
        "entrypoint": "methods.echo:echo",
    }]
    _upload_expect(client, zip_bytes(_files_for(builtin), top="pkg"), 409, "METHOD_CONFLICT")


def test_plugin_lifecycle_methods_registry_and_shorthand(client):
    body = _upload_expect(client, kit_zip(), 201)
    data = body["data"]
    assert data["status"] == "uploaded" and data["method_count"] == 4
    assert len(data["methods"]) == 4
    assert all(m["registry_status"] == "not_registered" for m in data["methods"])

    # listing & filters
    lst = client.get("/plugins", params={"plugin_id": "testkit"}).json()["data"]
    assert lst["total"] == 1 and lst["items"][0]["status"] == "uploaded"
    assert client.get("/plugins", params={"status": "enabled"}).json()["data"]["total"] == 0
    detail = client.get("/plugins/testkit").json()["data"]
    assert detail["plugin_id"] == "testkit" and len(detail["versions"]) == 1
    assert client.get("/methods", params={"plugin_id": "testkit"}).json()["data"]["total"] == 0

    # invalid transitions while uploaded
    r = client.post("/plugins/testkit/versions/1.0.0/disable")
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_STATE"
    # shorthand requires version param (query or body)
    miss = client.post("/plugins/testkit/enable")
    assert miss.status_code == 400 and miss.json()["error"]["code"] == "VERSION_REQUIRED"
    miss_del = client.delete("/plugins/testkit")
    assert miss_del.status_code == 400 and miss_del.json()["error"]["code"] == "VERSION_REQUIRED"

    # enable via shorthand with body version
    en = client.post("/plugins/testkit/enable", json={"version": "1.0.0"})
    assert en.status_code == 200, en.text
    assert en.json()["data"]["status"] == "enabled"
    ver = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
    assert all(m["registry_status"] == "available" for m in ver["methods"])
    assert ver["methods"][0]["retry_policy"] is not None

    methods = client.get("/methods", params={"plugin_id": "testkit"}).json()["data"]
    assert methods["total"] == 4
    echo = next(m for m in methods["items"] if m["method_id"] == "testkit.echo")
    assert echo["provider_type"] == "plugin" and echo["provider_id"] == "testkit"
    assert echo["provider_version"] == "1.0.0" and echo["status"] == "available"
    assert echo["side_effect"] is False and echo["idempotency"] == "none"
    side = next(m for m in methods["items"] if m["method_id"] == "testkit.sideflaky")
    assert side["side_effect"] is True and side["idempotency"] == "client_key"
    assert client.get("/methods/testkit.echo").json()["data"]["versions"][0]["version"] == "1.0.0"
    assert client.get("/methods/testkit.echo/versions/1.0.0").json()["data"]["method_id"] == "testkit.echo"
    assert client.get("/methods/testkit.nope").status_code == 404
    assert client.get("/methods/testkit.echo/versions/9.9.9").status_code == 404
    # filters
    assert client.get("/methods", params={"method_id": "testkit.echo", "status": "available"}).json()["data"]["total"] == 1
    assert client.get("/methods", params={"provider_type": "plugin"}).json()["data"]["total"] == 4

    # disable
    dis = client.post("/plugins/testkit/versions/1.0.0/disable")
    assert dis.json()["data"]["status"] == "disabled"
    assert all(m["registry_status"] == "disabled"
               for m in client.get("/plugins/testkit/versions/1.0.0").json()["data"]["methods"])
    assert client.get("/methods", params={"method_id": "testkit.echo"}).json()["data"]["items"][0]["status"] == "disabled"
    # disable is idempotent
    assert client.post("/plugins/testkit/versions/1.0.0/disable").json()["data"]["status"] == "disabled"

    # re-enable (must not self-conflict)
    en2 = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert en2.status_code == 200 and en2.json()["data"]["status"] == "enabled"

    # uninstall moves files to cold storage and disables methods
    un = client.post("/plugins/testkit/uninstall", params={"version": "1.0.0"})
    assert un.status_code == 200, un.text
    ud = un.json()["data"]
    assert ud["status"] == "uninstalled" and ud["install_path"] is None and ud["cold_path"]
    assert os.path.isdir(ud["cold_path"])
    assert all(m["registry_status"] == "disabled" for m in ud["methods"])
    # uninstall idempotent; enable from uninstalled restores files from cold storage
    assert client.post("/plugins/testkit/versions/1.0.0/uninstall").json()["data"]["status"] == "uninstalled"
    restored = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert restored.status_code == 200, restored.text
    rd = restored.json()["data"]
    assert rd["status"] == "enabled" and rd["install_path"] and os.path.isdir(rd["install_path"])
    assert rd["cold_path"] is None and not os.path.exists(ud["cold_path"])
    assert all(m["registry_status"] == "available" for m in rd["methods"])
    assert client.get("/methods", params={"plugin_id": "testkit"}).json()["data"]["items"][0]["status"] == "available"

    # uninstall again and delete via versioned endpoint physically removes cold files
    un2 = client.post("/plugins/testkit/uninstall", params={"version": "1.0.0"})
    assert un2.status_code == 200, un2.text
    ud2 = un2.json()["data"]
    assert ud2["status"] == "uninstalled" and ud2["cold_path"] and os.path.isdir(ud2["cold_path"])
    cold = ud2["cold_path"]
    dele = client.delete("/plugins/testkit/versions/1.0.0")
    assert dele.status_code == 200 and dele.json()["data"]["deleted"] is True
    assert not os.path.exists(cold)
    assert client.get("/plugins/testkit/versions/1.0.0").status_code == 404
    assert client.get("/plugins/testkit").status_code == 404
    assert client.get("/methods/testkit.echo").status_code == 404
    assert client.get("/methods").json()["data"]["total"] >= 6  # built-ins remain


def test_enable_uninstalled_without_cold_backup_keeps_uninstalled_state(client):
    assert upload_plugin(client, kit_zip()).status_code == 201
    _enable(client)
    un = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert un.status_code == 200, un.text
    cold = un.json()["data"]["cold_path"]
    assert cold and os.path.isdir(cold)
    shutil.rmtree(cold)
    r = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert r.status_code == 422 and r.json()["error"]["code"] == "PLUGIN_LOAD_FAILED"
    detail = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
    assert detail["status"] == "uninstalled"
    assert detail["install_path"] is None
    assert all(m["registry_status"] == "disabled" for m in detail["methods"])


def test_enable_restored_uninstalled_that_fails_to_load_marks_failed(client):
    assert upload_plugin(client, kit_zip()).status_code == 201
    _enable(client)
    un = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert un.status_code == 200, un.text
    cold = un.json()["data"]["cold_path"]
    with open(os.path.join(cold, "methods", "echo.py"), "w", encoding="utf-8") as handle:
        handle.write("raise RuntimeError('restored plugin boom')\n")
    r = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert r.status_code == 422 and r.json()["error"]["code"] == "PLUGIN_LOAD_FAILED"
    detail = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
    assert detail["status"] == "failed"
    assert detail["install_path"] and os.path.isdir(detail["install_path"])
    assert detail["cold_path"] is None
    assert all(m["registry_status"] == "disabled" for m in detail["methods"])


# ---------------------------------------------------------------------------
# Runtime execution of plugin methods
# ---------------------------------------------------------------------------
def _plugin_run_task(task_id: str, method: str, inputs: dict, retry: dict | None = None,
                     node_timeout: float | None = None) -> dict:
    cfg: dict = {"method_id": method, "method_version": "1.0.0", "inputs": inputs}
    if retry is not None:
        cfg["retry"] = retry
    if node_timeout is not None:
        cfg["timeout"] = node_timeout
    return {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            start_node(),
            {"node_id": "call", "node_type": "method", "config": cfg},
            end_node(output_mapping={"result": {"$ref": "nodes.call.output"}}),
        ],
        "edges": [edge("start", "call"), edge("call", "end")],
    }


def test_plugin_method_executes_and_retries_are_controlled(client):
    _upload_expect(client, kit_zip(), 201)
    _enable(client)

    publish(client, _plugin_run_task("plg_echo", "testkit.echo", {"hello": "world"}))
    rid = start_run(client, "plg_echo")["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    out = run["output"]["result"]
    assert out["echo"] == {"hello": "world"}
    assert out["run_id"] == rid and out["attempt"] == 1 and out["execution_id"]
    assert out["idempotency_key"] == ""

    # execution_error retried according to node retry policy
    publish(client, _plugin_run_task(
        "plg_retry", "testkit.flaky", {"fail_times": 1, "key": "r"},
        retry={"max_attempts": 3, "delay_seconds": 0.01},
    ))
    rid = start_run(client, "plg_retry")["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    assert run["output"]["result"]["attempts"] == 2
    node_items = client.get(f"/runs/{rid}/nodes", params={"page_size": 100}).json()["data"]["items"]
    flaky_nodes = [n for n in node_items if n["node_id"] == "call"]
    assert len(flaky_nodes) == 1 and flaky_nodes[0]["attempt"] == 2 and flaky_nodes[0]["status"] == "success"
    events = [e["event_type"] for e in client.get(f"/runs/{rid}/events", params={"page_size": 100}).json()["data"]["items"]]
    assert "NODE_RETRY_SCHEDULED" in events

    # business_error is never retried
    publish(client, _plugin_run_task(
        "plg_biz", "testkit.flaky", {"fail_times": 1, "error_kind": "business"},
        retry={"max_attempts": 3, "delay_seconds": 0},
    ))
    rid = start_run(client, "plg_biz")["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "TESTKIT_BUSINESS"
    nodes = run_nodes(client, rid)
    assert nodes["call"]["attempt"] == 1 and nodes["call"]["status"] == "failed"
    assert nodes["call"]["error"]["code"] == "TESTKIT_BUSINESS"

    # publish a task while the plugin is enabled, then disable the plugin
    publish(client, _plugin_run_task("plg_before_disable", "testkit.echo", {"a": 1}))
    client.post("/plugins/testkit/versions/1.0.0/disable")

    # publishing a draft that needs the disabled method fails validation
    draft = _plugin_run_task("plg_disabled", "testkit.echo", {})
    assert client.post("/tasks", json=draft).status_code == 201
    r = client.post("/tasks/plg_disabled/versions/1.0.0/publish")
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "TASK_VALIDATION_ERROR"
    assert any(d.get("code") == "METHOD_DISABLED" for d in err["details"])

    # creating a Run for the already published task is rejected with METHOD_DISABLED
    rr = client.post("/tasks/plg_before_disable/versions/1.0.0/run", json={"input": {}})
    assert rr.status_code == 409, rr.text
    assert rr.json()["error"]["code"] == "METHOD_DISABLED"

    # built-in methods are unaffected by the plugin being disabled
    publish(client, _plugin_run_task("plg_still_ok", "core.log", {"message": "builtin"}))
    assert client.post("/tasks/plg_still_ok/versions/1.0.0/run", json={"input": {}}).status_code == 201


def test_plugin_load_failure_marks_failed_and_can_be_retried_or_removed(client):
    # missing Python requirement
    files = kit_files()
    files["requirements.txt"] = "definitely-not-installed-pkg-xyz==9.9.9\n"
    assert upload_plugin(client, zip_bytes(files, top="pkg")).status_code == 201
    r = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "PLUGIN_LOAD_FAILED"
    ver = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
    assert ver["status"] == "failed" and "not-installed" in ver["last_error"]
    # disable of failed plugin rejected; uninstall allowed
    d = client.post("/plugins/testkit/versions/1.0.0/disable")
    assert d.status_code == 409 and d.json()["error"]["code"] == "INVALID_STATE"
    assert client.post("/plugins/testkit/versions/1.0.0/uninstall").json()["data"]["status"] == "uninstalled"
    assert client.delete("/plugins/testkit/versions/1.0.0").status_code == 200

    # runtime import error inside plugin code
    broken = _kit_files_ns("broken")
    broken["methods/echo.py"] = "raise RuntimeError('plugin import boom')\n"
    assert upload_plugin(client, zip_bytes(broken, top="pkg")).status_code == 201
    r = client.post("/plugins/broken/versions/1.0.0/enable")
    assert r.status_code == 422 and r.json()["error"]["code"] == "PLUGIN_LOAD_FAILED"
    ver = client.get("/plugins/broken/versions/1.0.0").json()["data"]
    assert ver["status"] == "failed" and "boom" in ver["last_error"]
    # failed plugin can be uninstalled and deleted
    assert client.post("/plugins/broken/versions/1.0.0/uninstall").status_code == 200
    assert client.delete("/plugins/broken/versions/1.0.0").status_code == 200
    assert client.get("/plugins/broken").status_code == 404


# ---------------------------------------------------------------------------
# Dependency protection & frozen providers
# ---------------------------------------------------------------------------
def test_delete_blocked_by_published_task_ref_but_draft_does_not_block(client):
    _upload_expect(client, kit_zip(), 201)
    _enable(client)
    publish(client, _plugin_run_task("plg_ref_pub", "testkit.echo", {"a": 1}))
    # draft version referencing the same method
    draft = _plugin_run_task("plg_ref_draft", "testkit.echo", {"a": 1})
    draft["version"] = "1.0.0"
    assert client.post("/tasks", json=draft).status_code == 201
    # the task_version_dependencies table records refs at create time; published refs block deletion
    del_resp = client.delete("/plugins/testkit/versions/1.0.0")
    assert del_resp.status_code == 409, del_resp.text
    err = del_resp.json()["error"]
    assert err["code"] == "PLUGIN_DEPENDENCY_TASK_REF"
    details = err["details"]
    assert any(d.get("task_id") == "plg_ref_pub" for d in details)
    assert not any(d.get("task_id") == "plg_ref_draft" for d in details)
    # deprecating keeps the dependency protection (published or deprecated)
    client.post("/tasks/plg_ref_pub/versions/1.0.0/deprecate")
    del2 = client.delete("/plugins/testkit/versions/1.0.0")
    assert del2.status_code == 409 and del2.json()["error"]["code"] == "PLUGIN_DEPENDENCY_TASK_REF"
    # uninstall remains allowed (cold files kept) while task references exist? uninstall checks only active runs
    un = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert un.status_code == 200, un.text


def test_uninstall_blocked_by_active_or_interrupted_run(client):
    _upload_expect(client, kit_zip(), 201)
    _enable(client)
    publish(client, _plugin_run_task("plg_active", "testkit.blocker", {"seconds": 5}))
    rid = start_run(client, "plg_active")["run"]["run_id"]
    def _running():
        items = client.get(f"/runs/{rid}/nodes").json()["data"]["items"]
        return any(n["node_id"] == "call" and n["status"] == "running" for n in items)

    wait_until(_running, message="blocker node running")
    r = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    assert any(rid in (d.get("run_ids") or []) for d in err["details"])
    # delete is blocked by the same active run
    d = client.delete("/plugins/testkit/versions/1.0.0")
    assert d.status_code == 409 and d.json()["error"]["code"] == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    # cooperative cancel lets the run terminate; then uninstall succeeds
    client.post(f"/runs/{rid}/cancel")
    run = poll_run(client, rid)
    assert run["status"] == "cancelled", run
    assert client.post("/plugins/testkit/versions/1.0.0/uninstall").status_code == 200


def test_plugin_reload_on_engine_restart_and_failed_loading_does_not_block_startup(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory()
    engine1 = Engine(settings)
    app1 = create_app(settings=settings, engine=engine1)
    with TestClient(app1) as c1:
        assert upload_plugin(c1, kit_zip()).status_code == 201
        _enable(c1)
        # second plugin whose files we will delete before restart
        broken = _kit_files_ns("gone")
        assert upload_plugin(c1, zip_bytes(broken, top="pkg")).status_code == 201
        assert c1.post("/plugins/gone/versions/1.0.0/enable").status_code == 200
        gone_path = c1.get("/plugins/gone/versions/1.0.0").json()["data"]["install_path"]
    # simulate lost plugin files on disk
    import shutil
    shutil.rmtree(gone_path)

    engine2 = Engine(settings)
    app2 = create_app(settings=settings, engine=engine2)
    with TestClient(app2) as c2:
        assert c2.get("/healthz").status_code == 200
        # enabled plugin with intact files is available again
        assert c2.get("/methods/testkit.echo/versions/1.0.0").json()["data"]["status"] == "available"
        # plugin with missing files is marked failed on startup, engine still ready
        gone = c2.get("/plugins/gone/versions/1.0.0").json()["data"]
        assert gone["status"] == "failed" and gone["last_error"]
        assert c2.get("/readyz").status_code == 200
        publish(c2, _plugin_run_task("plg_after_restart", "testkit.echo", {"re": 1}))
        run = poll_run(c2, start_run(c2, "plg_after_restart")["run"]["run_id"])
        assert run["status"] == "success" and run["output"]["result"]["echo"] == {"re": 1}


def test_stale_cross_platform_install_path_is_repaired_on_startup(settings_factory):
    """DB copied from another OS keeps a foreign absolute install_path; startup must recover."""
    import sqlite3
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory()
    engine1 = Engine(settings)
    app1 = create_app(settings=settings, engine=engine1)
    with TestClient(app1) as c1:
        assert upload_plugin(c1, kit_zip()).status_code == 201
        _enable(c1)
        canonical = c1.get("/plugins/testkit/versions/1.0.0").json()["data"]["install_path"]
    con = sqlite3.connect(settings.engine_db_path)
    try:
        con.execute(
            "UPDATE plugin_versions SET install_path=?, status='failed', last_error=?"
            " WHERE plugin_id='testkit' AND version='1.0.0'",
            (r"D:\duracron\plugins\testkit\1.0.0",
             "plugin files are missing from the plugin directory"),
        )
        con.commit()
    finally:
        con.close()

    engine2 = Engine(settings)
    app2 = create_app(settings=settings, engine=engine2)
    with TestClient(app2) as c2:
        data = c2.get("/plugins/testkit/versions/1.0.0").json()["data"]
        assert data["status"] == "enabled", data
        assert data["last_error"] is None
        assert data["install_path"] == canonical
        assert c2.get("/methods/testkit.echo/versions/1.0.0").json()["data"]["status"] == "available"


def _direct_engine(settings_factory, **overrides):
    from app.engine import Engine
    settings = settings_factory(**overrides)
    return Engine(settings)


def _submit_direct(engine, task: dict, input_data: dict | None = None) -> str:
    task_id = task["task_id"]
    engine.task_service.create_task(task)
    engine.task_service.publish(task_id, task["version"])
    res = engine.run_service.create_run_from_task(task_id, task["version"], input_data or {})
    return res["run"]["run_id"]


def test_frozen_provider_disabled_still_resumes_but_missing_fails(settings_factory):
    from app.execution.interface import FailureInfo

    engine = _direct_engine(settings_factory)
    assert engine.plugin_manager.upload_plugin(kit_zip()).get("status") == "uploaded"
    engine.plugin_manager.enable_plugin("testkit", "1.0.0")

    # --- disabled provider still resolvable for a frozen run ---
    task = _plugin_run_task("plg_frozen_dis", "testkit.flaky", {"fail_times": 0, "key": "f"})
    rid = _submit_direct(engine, task)
    job = engine.backend.claim_job("w1", 5.0)
    assert job is not None and job.node_id == "call"
    # simulate an interrupted execution caused by an unconfirmed side effect
    outcome = engine.backend.commit_leaf_failure(job, "w1", job.lease_version, FailureInfo(
        status="execution_error",
        error={"code": "TESTKIT_FAIL", "message": "simulated", "details": []},
        side_effect=True, idempotency="client_key", client_key_present=False,
    ))
    assert outcome.status == "committed" and outcome.run_status == "interrupted"
    run = engine.backend.get_run_status(rid)
    assert run["status"] == "interrupted" and run["error"]["code"] == "SIDE_EFFECT_UNCONFIRMED"

    engine.plugin_manager.disable_plugin("testkit", "1.0.0")
    # uninstall is blocked while interrupted (still recoverable)
    try:
        engine.plugin_manager.uninstall_plugin("testkit", "1.0.0")
        raise AssertionError("uninstall should be blocked")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    resumed = engine.backend.resume_run(rid, allow_side_effect_retry=True)
    assert resumed["status"] in ("running", "pending", "waiting")
    job2 = engine.backend.claim_job("w2", 5.0)
    assert job2 is not None and job2.run_id == rid
    out = engine.backend.commit_leaf_success(job2, "w2", job2.lease_version, {"key": "f", "attempts": 1})
    assert out.status == "committed" and out.run_status == "success"

    # --- missing files: frozen provider unavailable -> run interrupted on recovery ---
    engine.plugin_manager.enable_plugin("testkit", "1.0.0")
    task2 = _plugin_run_task("plg_frozen_lost", "testkit.echo", {"a": 1})
    rid2 = _submit_direct(engine, task2)
    job3 = engine.backend.claim_job("w3", 0.05)  # short lease so it expires
    assert job3 is not None and job3.run_id == rid2
    # remove plugin files without going through uninstall (out-of-band loss)
    import shutil
    row = engine.plugin_manager.get_plugin_version("testkit", "1.0.0")
    shutil.rmtree(row["install_path"])
    engine.plugin_backend.unload(PluginKey("testkit", "1.0.0"))
    time.sleep(0.1)
    rec = engine.backend.recover_run(rid2)
    assert rec["status"] == "interrupted"
    assert rec["error"]["code"] == "FROZEN_PROVIDER_UNAVAILABLE"
    # resume is rejected with the same frozen-provider error
    try:
        engine.backend.resume_run(rid2)
        raise AssertionError("resume should fail")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "FROZEN_PROVIDER_UNAVAILABLE"


def test_uninstalled_plugin_frozen_resolution_respects_reload_setting(settings_factory):
    engine = _direct_engine(settings_factory)
    engine.plugin_manager.upload_plugin(kit_zip())
    engine.plugin_manager.enable_plugin("testkit", "1.0.0")
    # uninstall with no active runs -> moves to cold storage
    un = engine.plugin_manager.uninstall_plugin("testkit", "1.0.0")
    assert un["status"] == "uninstalled" and un["cold_path"]

    dep = {"method_id": "testkit.echo", "method_version": "1.0.0", "provider_type": "plugin",
           "provider_id": "testkit", "provider_version": "1.0.0"}
    engine.plugin_backend.unload(PluginKey("testkit", "1.0.0"))
    # default: uninstalled providers are NOT reloaded for frozen runs
    try:
        engine.registry.resolve_for_frozen_run(dep)
        raise AssertionError("expected FROZEN_PROVIDER_UNAVAILABLE")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "FROZEN_PROVIDER_UNAVAILABLE"

    # new engine with reload_uninstalled_for_recovery=True loads from cold storage
    engine2 = _direct_engine(settings_factory, reload_uninstalled_for_recovery=True)
    # share the same DB directory by copying? Instead create a fresh scenario on engine2:
    engine2.plugin_manager.upload_plugin(kit_zip())
    engine2.plugin_manager.enable_plugin("testkit", "1.0.0")
    engine2.plugin_manager.uninstall_plugin("testkit", "1.0.0")
    engine2.plugin_backend.unload(PluginKey("testkit", "1.0.0"))
    resolved = engine2.registry.resolve_for_frozen_run(dep)
    assert resolved.provider_type == "plugin" and isinstance(resolved.executor, MethodRef)
