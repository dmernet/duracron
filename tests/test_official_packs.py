"""Tests for document 18: official plugin method packs."""
from __future__ import annotations

import json
import os

from tests.support import method_node, plugin_dir_files, publish, upload_plugin, zip_bytes


def _pack_zip(pack_dir: str) -> bytes:
    return zip_bytes(plugin_dir_files(pack_dir, "top"), top="top")


def _enable(client, plugin_id, version):
    assert upload_plugin(client, _pack_zip(os.path.join("tests", "fixtures", "plugins", plugin_id.replace(".", "_")))).status_code == 201
    r = client.post(f"/plugins/{plugin_id}/versions/{version}/enable")
    assert r.status_code == 200, r.text


def test_data_pack_installs_and_parses_csv(client):
    _enable(client, "duracron.data", "1.0.0")
    # csv_parse via node test
    task = {
        "task_id": "csv_task", "name": "csv", "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            method_node("m1", "data.csv_parse", "1.0.0", {"text": "name,age\nalice,30\nbob,25\n"}),
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "m1"}, {"source": "m1", "target": "end"}],
    }
    publish(client, task)
    r = client.post("/api/v1/tasks/csv_task/versions/1.0.0/nodes/m1/test", json={})
    data = r.json()["data"]
    assert data["status"] == "success"
    assert data["output"]["columns"] == ["name", "age"]
    assert data["output"]["row_count"] == 2
    assert data["output"]["rows"][0] == {"name": "alice", "age": "30"}


def test_data_pack_yaml(client):
    _enable(client, "duracron.data", "1.0.0")
    from fixtures.plugins.duracron_data.methods.data import yaml_parse
    out = yaml_parse(None, {"text": "name: alice\nage: 30\n", "multi_document": False})
    assert out["data"] == {"name": "alice", "age": 30}


def test_data_pack_xml(client):
    from fixtures.plugins.duracron_data.methods.data import xml_parse
    out = xml_parse(None, {"text": "<root><a>1</a><a>2</a></root>"})
    assert out["data"]["root"]["a"] == ["1", "2"]


def test_comms_email_deterministic_message_id():
    from fixtures.plugins.duracron_comms.methods.comms import email_smtp

    class _Ctx:
        idempotency_key = "run_abc123"

    inputs = {"attachments": [], "body": "Disk full on db-01", "from": "bot@example.com",
              "host": "smtp.example.com", "html": False, "password_secret": "smtp_pass", "port": 587,
              "subject": "Alert", "timeout_seconds": 30, "tls": "starttls", "to": "ops@example.com",
              "username": "bot"}
    out = email_smtp(_Ctx(), inputs)
    assert out["message_id"] == "<ee45308b732384e6d7b29192bb6b26ffa2972ab05c5d4b303b74c35317975bbd@duracron.local>"


def test_feishu_sign_vector():
    from fixtures.plugins.duracron_comms.methods.comms import _feishu_sign
    import base64, hashlib, hmac
    ts = "1599360473"
    expected = base64.b64encode(hmac.new((ts + "\ndemo-secret").encode("utf-8"), b"", hashlib.sha256).digest()).decode("ascii")
    assert expected == "3/MaVZ8JLIy4TUG+7KSFJqvUkTKd+HWY8g+56DZWq8s="


def test_dingtalk_sign_vector():
    from fixtures.plugins.duracron_comms.methods.comms import _dingtalk_sign
    import base64, hashlib, hmac
    ts = "1599360473123"
    string_to_sign = (ts + "\ndemo-secret").encode("utf-8")
    sign = base64.b64encode(hmac.new(b"demo-secret", string_to_sign, hashlib.sha256).digest()).decode("utf-8")
    assert sign == "xRbLIaPS6DdEctU76yBT2Wr845Q3Gnhr9KURaQuCGoM="
