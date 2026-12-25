from scripts.review23_optimize import optimize


def test_offline_plan(engine):
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("""
            WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<50000)
            INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,
                subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,
                created_at,updated_at,finished_at,version,run_kind)
            SELECT 'hist'||i,'history','1','hash','api','success',0,'{}',0,0,i,i,i,1,'production' FROM n
        """)
    engine.db.dispose()
    result = optimize(engine.db.path, 45000)
    assert result["passed"] and result["restart"]["ids"] == [
        "hist" + str(i) for i in range(1, 201)
    ]


def test_pair_guards():
    from scripts.review23_pairs import compare

    b = [
        {"heartbeat": 5, "rss": 100, "claim": 10, "submit": 10, "list": 10}
        for _ in range(6)
    ]
    c = [
        {"heartbeat": 50, "rss": 120, "claim": 12, "submit": 12, "list": 12}
        for _ in range(6)
    ]
    assert compare({"B": b, "C": c})["passed"]
    c[-1]["heartbeat"] = 1000
    assert not compare({"B": b, "C": c})["passed"]


def test_saturation(engine):
    import time
    import pytest
    from app.core.errors import EngineError
    from support import simple_log_task
    from test_backend_recovery import _submit

    engine.settings.max_concurrent_runs = 40
    streams = engine.backend.streams
    for i in range(33):
        rid = _submit(engine, simple_log_task(f"live_{i}"))
        job = engine.backend.claim_job(f"producer_{i}", 60)
        assert job and job.run_id == rid

        def reserve():
            with engine.db.transaction() as c:
                streams.open(
                    c,
                    {"run_id": rid, "trigger_ref": "route"},
                    {"body_mode": "sse", "meta": {"options": {}}},
                    time.time(),
                )

        if i < 32:
            reserve()
        else:
            with pytest.raises(EngineError) as error:
                reserve()
            assert error.value.code == "STREAM_CAPACITY"
    assert streams.active() == 32
    assert engine.run_service.list_runs(page=1, page_size=20)["total"] == 33
    with engine.db.transaction() as c:
        c.exec_driver_sql("UPDATE stream_sessions SET last_data_at=0")
    streams.sweep()
    assert streams.active() == 0 and not streams.attached
    with engine.db.transaction() as c:
        c.exec_driver_sql("UPDATE stream_sessions SET expires_at=0")
    streams.sweep()
    with engine.db.read() as c:
        assert c.exec_driver_sql("SELECT retained FROM stream_budget").scalar() == 0


def test_upgrade_inventory(tmp_path, settings, monkeypatch):
    import shutil
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from alembic import command
    from fastapi.testclient import TestClient
    from app.main import create_app
    from scripts.review23_inventory import export, compare
    from test_alembic import _alembic_config
    from test_review22_functions import function_plugin
    from support import upload_plugin

    path = Path(settings.engine_db_path)
    path.parent.mkdir(exist_ok=True, parents=True)
    url = settings.database_url
    monkeypatch.setenv("ENGINE_DATABASE_URL", url)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    with TestClient(create_app(settings)) as client:
        upload_plugin(
            client,
            function_plugin("legacy", "legacy.echo", "def run():\n    return 'ok'\n"),
        ).raise_for_status()
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "UPDATE plugin_versions SET manifest_json=json_remove(manifest_json,'$.functions[0].errors','$.functions[0].examples')"
        )
        db.execute("""INSERT INTO idempotency_keys
               (id,scope,key,request_hash,response_status_code,response_body_json,created_at)
               VALUES ('old','route','one','hash',200,'{"ok": true}',1)""")
        db.commit()
    for rev in ("0002_supplements_05_18", "0005_business_plans", "0008_package_moves"):
        command.downgrade(cfg, rev)
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        sealed = tmp_path / (rev + ".db")
        shutil.copyfile(path, sealed)
        source = export(rev, sealed)
        assert source["source_revision"] == rev
        for _ in range(2):
            command.upgrade(cfg, "head")
        expected = [
            {
                "provider_id": "legacy",
                "provider_version": "1.0.0",
                "function_id": "legacy.echo",
                "version": "1.0.0",
                "missing_fields": ["errors", "examples"],
            }
        ]
        assert all(compare(source, path, expected, 1).values())
        for _ in range(2):
            with TestClient(create_app(settings)) as client:
                assert client.get("/readyz").status_code == 200
                with client.app.state.engine.db.read() as c:
                    assert c.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
                    assert not c.exec_driver_sql("PRAGMA foreign_key_check").all()
                    assert c.exec_driver_sql(
                        "SELECT response_body_mode,response_body_json FROM idempotency_keys WHERE id='old'"
                    ).one() == ("json", '{"ok": true}')
