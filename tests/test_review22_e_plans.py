"""22E.4 business plan crash recovery and receipt guards (A4/P8)."""
from __future__ import annotations

import json
import sqlite3

import pytest
from sqlalchemy import text

from support import upload_plugin, zip_bytes


def _business_zip(version="1.0.0", *, rows=None, include_task=False) -> bytes:
    files = {
        "manifest.json": "",
        "__init__.py": '"""testkit"""\n',
        "methods/__init__.py": "",
    }
    manifest = {
        "plugin_id": "testkit", "name": "Testkit Plugin", "version": version,
        "description": "business bundle", "engine_api_version": "^1.0",
        "entrypoint": "__init__.py",
        "methods": [{
            "method_id": "testkit.echo", "name": "echo", "version": version,
            "entrypoint": "methods.echo:echo",
            "input_schema": {"type": "object"}, "output_schema": {"type": "object"},
            "timeout": 10, "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "none", "side_effect": False,
        }],
        "resources": {"schemas": ["resources/schemas/orders.json"]},
    }
    files["methods/echo.py"] = (
        "def echo(context, inputs):\n"
        "    return {'echo': inputs}\n"
    )
    files["resources/schemas/orders.json"] = json.dumps(dict(
        key="orders", table="orders", revision=1,
        columns=[dict(name="id", type="integer", primary=True),
                 dict(name="label", type="text")],
    ))
    if rows is not None:
        manifest["resources"]["seeds"] = ["resources/seeds/test.json"]
        files["resources/seeds/test.json"] = json.dumps(
            dict(key="test", schema="orders", match=["id"], rows=rows)
        )
    if include_task:
        manifest["resources"]["tasks"] = ["resources/tasks/hello.json"]
        files["resources/tasks/hello.json"] = json.dumps({
            "task_id": "testkit.btask", "name": "Business task", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "nodes": [
                {"node_id": "start", "node_type": "start", "config": {}},
                {"node_id": "call", "node_type": "method",
                 "config": {"method_id": "testkit.echo", "method_version": version,
                            "inputs": {}}},
                {"node_id": "end", "node_type": "end", "config": {}},
            ],
            "edges": [{"source": "start", "target": "call"},
                      {"source": "call", "target": "end"}],
        })
    files["manifest.json"] = json.dumps(manifest)
    return zip_bytes(files, top="testkit_plugin")


def _upload(client, version="1.0.0", **kwargs):
    response = upload_plugin(client, _business_zip(version, **kwargs))
    assert response.status_code == 201, response.text
    url = f"/api/v1/plugins/testkit/versions/{version}/resources/"
    preview = client.post(url + "preview", json={})
    assert preview.status_code == 200, preview.text
    return url, preview.json()["data"]


def _business_rows(engine, sql):
    conn = sqlite3.connect(engine.business.path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _meta_scalar(engine, sql):
    with engine.db.read() as conn:
        return conn.scalar(text(sql))


def _meta_scalar(engine, sql):
    with engine.db.read() as conn:
        return conn.scalar(text(sql))


def _business_exec(engine, sql, params=()):
    conn = sqlite3.connect(engine.business.path)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _ops(engine):
    with engine.db.read() as conn:
        return {
            "imports": conn.scalar(text("SELECT count(*) FROM bundle_imports")),
            "audits": conn.scalar(
                text("SELECT count(*) FROM management_audit WHERE action='BUNDLE_IMPORT'")
            ),
            "ops": conn.execute(text(
                "SELECT operation_id, phase, failure_code FROM bundle_operations ORDER BY created_at"
            )).mappings().all(),
        }


def test_pending_metadata_only_recovery_requires_new_preview(client, monkeypatch):
    engine = client.app.state.engine
    url, preview = _upload(client, "1.0.0", rows=[{"id": 1, "label": "old"}], include_task=True)
    plan_id = preview["plan_id"]
    coordinator = engine.bundle_service.plans
    with monkeypatch.context() as patch:
        patch.setattr(
            engine.business, "apply_changes",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash before business write")),
        )
        with pytest.raises(RuntimeError):
            client.post(url + "apply", json={"plan_id": plan_id})
    ops = _ops(engine)
    assert len(ops["ops"]) == 1 and ops["ops"][0]["phase"] == "PREPARED"
    op_id = ops["ops"][0]["operation_id"]
    assert _business_rows(engine, "SELECT name FROM sqlite_master WHERE name='orders'") == []
    assert ops["imports"] == 0 and ops["audits"] == 0

    # Restart recovery sees no receipt, marks FAILED and does not replay effects.
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    restarted = Engine(engine.settings)
    with TestClient(create_app(settings=engine.settings, engine=restarted)) as c2:
        op = c2.get(f"/api/v1/bundle-operations/{op_id}").json()["data"]
        assert op["phase"] == "FAILED" and op["failure_code"] == "NO_RECEIPT"
        assert _business_rows(restarted, "SELECT name FROM sqlite_master WHERE name='orders'") == []
        stale = c2.post(url + "apply", json={"plan_id": plan_id})
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "BUNDLE_PLAN_STALE"
        # A fresh preview revalidates inputs and succeeds once.
        fresh = c2.post(url + "preview", json={})
        assert fresh.status_code == 200
        applied = c2.post(url + "apply", json={"plan_id": fresh.json()["data"]["plan_id"]})
        assert applied.status_code == 201, applied.text
        assert _business_rows(restarted, "SELECT id, label FROM orders") == [(1, "old")]
        assert _business_rows(restarted, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]
        counts = _ops(restarted)
        assert counts["imports"] == 1 and counts["audits"] == 1
        assert _meta_scalar(restarted, "SELECT count(*) FROM task_versions WHERE task_id='testkit.btask'") == 1


def test_receipt_committed_recovery_finalizes_metadata_once(client, monkeypatch):
    engine = client.app.state.engine
    url, preview = _upload(client, "1.0.0", rows=[{"id": 1, "label": "old"}], include_task=True)
    plan_id = preview["plan_id"]
    coordinator = engine.bundle_service.plans

    def broken_finalize(*args, **kwargs):
        raise RuntimeError("crash after receipt commit")

    with monkeypatch.context() as patch:
        patch.setattr(coordinator, "finalize", broken_finalize)
        failed = client.post(url + "apply", json={"plan_id": plan_id})
    assert failed.status_code == 503, failed.text
    op_id = failed.json()["error"]["details"][0]["operation_id"]
    op = client.get(f"/api/v1/bundle-operations/{op_id}").json()["data"]
    assert op["phase"] == "RECOVERY_REQUIRED"
    assert _business_rows(engine, "SELECT id, label FROM orders") == [(1, "old")]
    assert _business_rows(engine, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]
    before = _ops(engine)
    assert before["imports"] == 0 and before["audits"] == 0
    assert _meta_scalar(
        engine, "SELECT count(*) FROM task_versions WHERE task_id='testkit.btask'") == 0

    # Restart recovery finalizes metadata with the existing operation identity.
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    restarted = Engine(engine.settings)
    with TestClient(create_app(settings=engine.settings, engine=restarted)) as c2:
        op = c2.get(f"/api/v1/bundle-operations/{op_id}").json()["data"]
        assert op["phase"] == "COMPLETED" and op["failure_code"] is None
        assert _business_rows(restarted, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]
        assert _business_rows(restarted, "SELECT count(*) FROM orders") == [(1,)]
        assert _meta_scalar(restarted, "SELECT count(*) FROM task_versions WHERE task_id='testkit.btask'") == 1
        counts = _ops(restarted)
        assert counts["imports"] == 1 and counts["audits"] == 1

        # Repeated recovery or retry observes completion without new effects.
        c2.app.state.engine.bundle_service.plans.recover()
        retried = c2.post(url + "apply", json={"plan_id": plan_id})
        assert retried.status_code == 201, retried.text
        assert retried.json()["data"]["operation_id"] == op_id
        again = c2.post(f"/api/v1/bundle-operations/{op_id}/retry")
        assert again.status_code == 200
        assert again.json()["data"]["operation_id"] == op_id
        assert _business_rows(restarted, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]
        assert _business_rows(restarted, "SELECT count(*) FROM orders") == [(1,)]
        final_counts = _ops(restarted)
        assert final_counts["imports"] == 1 and final_counts["audits"] == 1


def test_receipt_mismatch_and_storage_failure_retain_reconcile_state(client, monkeypatch):
    engine = client.app.state.engine
    url, preview = _upload(client, "1.0.0", rows=[{"id": 1, "label": "old"}], include_task=True)
    plan_id = preview["plan_id"]
    coordinator = engine.bundle_service.plans
    with monkeypatch.context() as patch:
        patch.setattr(
            coordinator, "finalize",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("crash after receipt")),
        )
        failed = client.post(url + "apply", json={"plan_id": plan_id})
    assert failed.status_code == 503
    op_id = failed.json()["error"]["details"][0]["operation_id"]

    # Tamper the receipt and keep a local edit: never finalize or overwrite.
    _business_exec(engine, "UPDATE orders SET label='local-edit' WHERE id=1")
    _business_exec(engine, "UPDATE dc_bundle_receipts SET digest='tampered'")
    mismatch = client.post(f"/api/v1/bundle-operations/{op_id}/retry")
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "BUNDLE_IMPORT_CONFLICT"
    op = client.get(f"/api/v1/bundle-operations/{op_id}").json()["data"]
    assert op["phase"] == "RECOVERY_REQUIRED" and op["failure_code"] == "RECEIPT_MISMATCH"
    assert _business_rows(engine, "SELECT id, label FROM orders") == [(1, "local-edit")]
    counts = _ops(engine)
    assert counts["imports"] == 0 and counts["audits"] == 0
    assert _meta_scalar(
        engine, "SELECT count(*) FROM task_versions WHERE task_id='testkit.btask'") == 0

    # Unreadable business storage is distinguished from a confirmed missing receipt.
    from app.core.errors import EngineError

    def unavailable(db, op):
        raise EngineError("BUNDLE_IMPORT_CONFLICT", "Business store rejected plan: OperationalError",
                          http_status=409)

    with monkeypatch.context() as patch:
        patch.setattr(engine.business, "lookup_receipt", unavailable)
        unreadable = client.post(f"/api/v1/bundle-operations/{op_id}/retry")
    assert unreadable.status_code == 503
    assert unreadable.json()["error"]["code"] == "RECOVERY_REQUIRED"
    op = client.get(f"/api/v1/bundle-operations/{op_id}").json()["data"]
    assert op["phase"] == "RECOVERY_REQUIRED" and op["failure_code"] == "STORAGE_UNAVAILABLE"


def test_metadata_committed_reply_lost_and_stale_inputs_revalidated(client):
    engine = client.app.state.engine
    url, preview = _upload(client, "1.0.0", rows=[{"id": 1, "label": "old"}], include_task=True)
    plan_id = preview["plan_id"]
    applied = client.post(url + "apply", json={"plan_id": plan_id})
    assert applied.status_code == 201, applied.text
    op_id = applied.json()["data"]["operation_id"]
    counts = _ops(engine)
    assert counts["imports"] == 1 and counts["audits"] == 1

    # Reply lost: repeat the same plan and observe completion without new effects.
    repeat = client.post(url + "apply", json={"plan_id": plan_id})
    assert repeat.status_code == 201, repeat.text
    assert repeat.json()["data"]["operation_id"] == op_id
    again = client.post(f"/api/v1/bundle-operations/{op_id}/retry")
    assert again.status_code == 200 and again.json()["data"]["operation_id"] == op_id
    assert _ops(engine)["imports"] == 1 and _ops(engine)["audits"] == 1
    assert _business_rows(engine, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]

    # Stale inputs: mutate business data after preview and before apply.
    url2, preview2 = _upload(client, "2.0.0", rows=[{"id": 2, "label": "two"}])
    assert preview2["summary"]["create"] >= 1
    _business_exec(engine, "INSERT INTO orders(id, label) VALUES (2, 'changed')")
    stale = client.post(url2 + "apply", json={"plan_id": preview2["plan_id"]})
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] in ("BUNDLE_PLAN_STALE", "BUNDLE_IMPORT_CONFLICT")
    counts = _ops(engine)
    assert counts["imports"] == 1 and counts["audits"] == 1
    assert _business_rows(engine, "SELECT count(*) FROM dc_bundle_receipts") == [(1,)]
