"""Optional read-only debug DB viewer API (ENGINE_DEBUG_DB_API=true)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.engine import Engine
from app.main import create_app

TASK = {
    "task_id": "dbg_t1",
    "name": "Debug test task",
    "version": "1.0.0",
    "entry_node_id": "start",
    "trigger_types": ["api"],
    "settings": {"timeout": 30},
    "nodes": [
        {"node_id": "start", "node_type": "start", "config": {}},
        {"node_id": "log", "node_type": "method", "config": {
            "method_id": "core.log", "method_version": "1.0.0",
            "inputs": {"message": "debug db test"},
        }},
        {"node_id": "end", "node_type": "end", "config": {}},
    ],
    "edges": [{"source": "start", "target": "log"}, {"source": "log", "target": "end"}],
}


def _client(settings_factory, **overrides) -> TestClient:
    settings = settings_factory(**overrides)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    return TestClient(app)


def _seed_task(c: TestClient) -> None:
    r = c.post("/tasks", json=TASK)
    assert r.status_code == 201, r.text
    r = c.post("/tasks/dbg_t1/versions/1.0.0/publish")
    assert r.status_code == 200, r.text
    r = c.post("/tasks/dbg_t1/versions/1.0.0/run", json={"input": {}})
    assert r.status_code == 201, r.text


def test_debug_db_api_disabled_by_default(settings_factory):
    with _client(settings_factory) as c:
        r = c.get("/debug/db/tables")
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "DEBUG_DB_API_DISABLED"
        r = c.post("/debug/db/query", json={"sql": "SELECT 1"})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "DEBUG_DB_API_DISABLED"
        r = c.get("/debug/db/tables/tasks")
        assert r.status_code == 403


def test_debug_db_api_respects_admin_token(settings_factory):
    with _client(settings_factory, debug_db_api=True, admin_token="secret-token") as c:
        r = c.get("/debug/db/tables")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "UNAUTHORIZED"
        r = c.get("/debug/db/tables", headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401
        r = c.get("/debug/db/tables", headers={"Authorization": "Bearer secret-token"})
        assert r.status_code == 200
        assert r.json()["data"]["exists"] is True


def test_debug_db_lists_tables_and_business_db(settings_factory):
    settings = settings_factory(debug_db_api=True)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as c:
        _seed_task(c)
        r = c.get("/debug/db/tables?db=engine")
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["db"] == "engine" and data["exists"] is True
        names = {t["name"]: t for t in data["tables"]}
        for expected in ("tasks", "task_versions", "runs", "node_executions", "execution_jobs",
                         "execution_checkpoints", "execution_events", "idempotency_keys", "method_registry"):
            assert expected in names, expected
        assert names["tasks"]["rows"] == 1
        assert names["runs"]["rows"] == 1
        assert names["task_versions"]["rows"] == 1

        # business.db is created (empty) by the business adapter at startup
        rb = c.get("/debug/db/tables?db=business")
        assert rb.status_code == 200
        assert rb.json()["data"]["exists"] is True
        assert rb.json()["data"]["tables"] == []

        # create tables in business.db and verify they are listed and browsable
        bpath = Path(settings.business_db_path)
        conn = sqlite3.connect(str(bpath))
        conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT, qty INTEGER)")
        conn.execute("INSERT INTO widgets (name, qty) VALUES ('bolt', 7), ('nut', 3)")
        conn.commit()
        conn.close()

        rb2 = c.get("/debug/db/tables?db=business")
        assert rb2.status_code == 200
        assert rb2.json()["data"]["exists"] is True
        assert rb2.json()["data"]["tables"] == [{"name": "widgets", "type": "table", "rows": 2}]
        rq = c.post("/debug/db/query", json={"db": "business", "sql": "SELECT name, qty FROM widgets ORDER BY id"})
        assert rq.status_code == 200
        d = rq.json()["data"]
        assert d["columns"] == ["name", "qty"]
        assert d["rows"] == [["bolt", 7], ["nut", 3]]
        assert d["row_count"] == 2 and d["truncated"] is False

        # invalid db name
        bad = c.get("/debug/db/tables?db=other")
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "INVALID_REQUEST"


def test_debug_db_table_browse_schema_and_pagination(settings_factory):
    with _client(settings_factory, debug_db_api=True) as c:
        _seed_task(c)
        r = c.get("/debug/db/tables/tasks?db=engine&page=1&page_size=10")
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["table"] == "tasks" and d["type"] == "table"
        assert d["total"] == 1 and d["page"] == 1 and d["page_size"] == 10
        col_names = [col["name"] for col in d["columns"]]
        assert "task_id" in col_names and "name" in col_names
        assert "task_id" in d["column_names"] and "name" in d["column_names"]
        assert any(col["pk"] for col in d["columns"] if col["name"] == "task_id")
        assert isinstance(d["indexes"], list)
        row_dict = dict(zip(d["column_names"], d["rows"][0]))
        assert row_dict["task_id"] == "dbg_t1"
        assert row_dict["name"] == "Debug test task"

        # page beyond last row -> empty rows, total preserved
        r2 = c.get("/debug/db/tables/tasks?db=engine&page=9&page_size=10")
        assert r2.status_code == 200
        assert r2.json()["data"]["rows"] == [] and r2.json()["data"]["total"] == 1

        # runs table has JSON-ish text columns and byte-free values
        rr = c.get("/debug/db/tables/runs?db=engine&page=1&page_size=5")
        assert rr.status_code == 200
        rnames = rr.json()["data"]["column_names"]
        assert "run_id" in rnames and "status" in rnames

        missing = c.get("/debug/db/tables/not_a_table?db=engine")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "DEBUG_TABLE_NOT_FOUND"

        # missing business db file -> DEBUG_DB_NOT_FOUND
        bpath = Path(c.app.state.engine.settings.business_db_path)
        for suffix in ("", "-wal", "-shm"):
            Path(str(bpath) + suffix).unlink(missing_ok=True)
        missing_business = c.get("/debug/db/tables/widgets?db=business")
        assert missing_business.status_code == 404
        assert missing_business.json()["error"]["code"] == "DEBUG_DB_NOT_FOUND"


def test_debug_db_query_readonly_allowlist_and_limits(settings_factory):
    with _client(settings_factory, debug_db_api=True) as c:
        _seed_task(c)

        # basic SELECT with comment prefix
        r = c.post("/debug/db/query", json={"sql": "-- comment\n/* block */ SELECT task_id, name FROM tasks ORDER BY task_id"})
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["columns"] == ["task_id", "name"]
        assert d["rows"] == [["dbg_t1", "Debug test task"]]
        assert d["truncated"] is False and d["limit"] == 100

        # positional and named params
        r = c.post("/debug/db/query", json={"sql": "SELECT name FROM tasks WHERE task_id = ?", "params": ["dbg_t1"]})
        assert r.status_code == 200 and r.json()["data"]["rows"] == [["Debug test task"]]
        r = c.post("/debug/db/query", json={"sql": "SELECT name FROM tasks WHERE task_id = :tid", "params": {"tid": "dbg_t1"}})
        assert r.status_code == 200 and r.json()["data"]["rows"] == [["Debug test task"]]

        # CTE recursive + limit/truncated
        r = c.post("/debug/db/query", json={
            "sql": "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 10) SELECT x FROM cnt",
            "limit": 5,
        })
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["row_count"] == 5 and d["truncated"] is True and d["rows"] == [[1], [2], [3], [4], [5]]

        # EXPLAIN works
        r = c.post("/debug/db/query", json={"sql": "EXPLAIN QUERY PLAN SELECT * FROM tasks"})
        assert r.status_code == 200
        assert r.json()["data"]["row_count"] >= 1

        # string literal containing keyword is allowed (authorizer, not naive keyword scan)
        r = c.post("/debug/db/query", json={"sql": "SELECT 'delete from tasks' AS s"})
        assert r.status_code == 200 and r.json()["data"]["rows"] == [["delete from tasks"]]

        rejected_sqls = [
            "INSERT INTO tasks (task_id, name, created_at, updated_at) VALUES ('x','x',1,1)",
            "UPDATE tasks SET name = 'hacked'",
            "DELETE FROM tasks",
            "DROP TABLE tasks",
            "CREATE TABLE x (a INTEGER)",
            "PRAGMA table_info(tasks)",
            "ATTACH DATABASE 'x.db' AS x",
            "WITH x AS (SELECT 1) DELETE FROM tasks",
            "SELECT 1; SELECT 2;",
            "SELECT * FROM not_a_table",
            "SELECT * FROM tasks WHERE",
            "",
            "   ",
        ]
        for sql in rejected_sqls:
            rr = c.post("/debug/db/query", json={"sql": sql})
            assert rr.status_code == 400, (sql, rr.status_code, rr.text)
            assert rr.json()["error"]["code"] == "DEBUG_QUERY_REJECTED", (sql, rr.text)

        # data must be untouched
        r = c.post("/debug/db/query", json={"sql": "SELECT COUNT(*) AS c FROM tasks"})
        assert r.json()["data"]["rows"] == [[1]]

        # invalid limit / params types
        assert c.post("/debug/db/query", json={"sql": "SELECT 1", "limit": 501}).status_code == 400
        assert c.post("/debug/db/query", json={"sql": "SELECT 1", "limit": 0}).status_code == 400
        assert c.post("/debug/db/query", json={"sql": "SELECT 1", "limit": "10"}).status_code == 400
        assert c.post("/debug/db/query", json={"sql": "SELECT 1", "params": "x"}).status_code == 400
        # non-object body / invalid db / missing business db
        assert c.post("/debug/db/query", json={"sql": "SELECT 1", "db": "nope"}).status_code == 400
        # remove the empty business db to exercise the missing-database path
        import os
        for name in os.listdir(Path(c.app.state.engine.settings.business_db_path).parent):
            if name.startswith("business.db"):
                (Path(c.app.state.engine.settings.business_db_path).parent / name).unlink(missing_ok=True)
        r = c.post("/debug/db/query", json={"db": "business", "sql": "SELECT 1"})
        assert r.status_code == 404 and r.json()["error"]["code"] == "DEBUG_DB_NOT_FOUND"


def test_debug_db_env_parsing(monkeypatch):
    monkeypatch.delenv("ENGINE_DEBUG_DB_API", raising=False)
    assert Settings.from_env().debug_db_api is False
    monkeypatch.setenv("ENGINE_DEBUG_DB_API", "true")
    assert Settings.from_env().debug_db_api is True
    monkeypatch.setenv("ENGINE_DEBUG_DB_API", "0")
    assert Settings.from_env().debug_db_api is False


def test_business_edit_permissions(settings_factory):
    url = "/debug/db/business/edit"
    body = {"db": "business", "action": "create", "table": "items", "columns": []}
    with _client(settings_factory, debug_db_api=True) as c:
        assert c.post(url, json=body).status_code == 403
    with _client(settings_factory, debug_db_api=True, debug_db_write=True, admin_token="secret") as c:
        assert c.post(url, json=body).status_code == 401
        c.headers["Authorization"] = "Bearer secret"
        assert c.post(url, json=dict(body, db="engine")).status_code == 403
        assert c.post(url, json=dict(body, table='x"; DROP TABLE items')).status_code == 400


def test_business_edit_roundtrip(settings_factory):
    with _client(settings_factory, debug_db_api=True, debug_db_write=True) as c:
        def edit(action, **payload):
            return c.post("/debug/db/business/edit", json={
                "db": "business", "table": "items", "action": action, **payload})

        def browse():
            return c.get("/debug/db/tables/items?db=business").json()["data"]

        assert edit("create", columns=[{"name": "name", "type": "TEXT"}]).status_code == 200
        assert edit("insert", values={"name": "O'Brien"}).status_code == 200
        assert edit("add_column", column={"name": "qty", "type": "INTEGER"}).status_code == 200
        data = browse()
        assert data["rows"] == [[1, "O'Brien", None]]
        token = data["edits"][0]
        assert edit("update", values={"id": 2}, **token).status_code == 400
        assert edit("update", values={"qty": "7", "name": ""}, **token).status_code == 200
        assert edit("update", values={"qty": None}, **token).status_code == 409
        assert browse()["rows"] == [[1, "", 7]]
        assert edit("update", values={"qty": None}, **browse()["edits"][0]).status_code == 200
        assert browse()["rows"] == [[1, "", None]]
        assert c.post("/debug/db/query", json={"db": "business", "sql": "DELETE FROM items"}).status_code != 200
