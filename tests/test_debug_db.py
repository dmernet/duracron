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


def _business_client(settings_factory, **overrides):
    return _client(settings_factory, debug_db_api=True, debug_db_write=True, **overrides)


def _raw_sql(c: TestClient, *statements):
    path = Path(c.app.state.engine.settings.business_db_path)
    conn = sqlite3.connect(str(path))
    for statement in statements:
        conn.execute(statement)
    conn.commit()
    conn.close()


def test_business_rest_permissions(settings_factory):
    with _client(settings_factory, debug_db_api=True) as c:
        r = c.post("/debug/db/business/tables", json={"name": "t", "columns": []})
        assert r.status_code == 403 and r.json()["error"]["code"] == "DEBUG_DB_API_DISABLED"
    with _business_client(settings_factory, admin_token="secret") as c:
        assert c.post("/debug/db/business/tables", json={"name": "t", "columns": []}).status_code == 401
        c.headers["Authorization"] = "Bearer secret"
        assert c.post("/debug/db/business/tables", json={"name": "t", "columns": []}).status_code == 200


def test_business_rest_table_column_row_crud(settings_factory):
    with _business_client(settings_factory) as c:
        base = "/debug/db/business/tables"
        r = c.post(base, json={
            "name": "items",
            "columns": [
                {"name": "name", "type": "TEXT", "notnull": True, "default": ""},
                {"name": "qty", "type": "INTEGER"},
            ],
        })
        assert r.status_code == 200, r.text
        created = r.json()["data"]
        assert created["table"] == "items" and created["columns"] == ["name", "qty"]
        assert created["schema_revision"]

        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        assert table["schema_revision"] == created["schema_revision"]
        assert table["rows"] == []
        assert [col["name"] for col in table["columns"]] == ["id", "name", "qty"]
        rev = table["schema_revision"]

        first = c.post(f"{base}/items/rows", json={"values": {"name": "a", "qty": 1}})
        assert first.status_code == 200, first.text
        first = first.json()["data"]
        assert first["row_id"] == "1" and first["revision"]
        second = c.post(f"{base}/items/rows", json={"values": {"name": "b", "qty": 2}}).json()["data"]
        assert second["row_id"] == "2"

        stale = c.patch(f"{base}/items/rows/1", json={"values": {"qty": 5}, "revision": "old"})
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "REVISION_CONFLICT"
        updated = c.patch(f"{base}/items/rows/1", json={"values": {"qty": 5}, "revision": first["revision"]})
        assert updated.status_code == 200, updated.text
        updated = updated.json()["data"]
        assert c.get("/debug/db/tables/items?db=business").json()["data"]["rows"] == [
            [1, "a", 5], [2, "b", 2]]
        assert c.patch(f"{base}/items/rows/1", json={"values": {"id": 9}, "revision": updated["revision"]}).status_code == 400

        # The legacy row token also invalidates after schema changes.
        c.post(f"{base}/items/columns", json={
            "column": {"name": "note", "type": "TEXT"}, "schema_revision": rev})
        renamed = c.patch(f"{base}/items/columns/note", json={"name": "memo", "schema_revision": rev})
        assert renamed.status_code == 409 and renamed.json()["error"]["code"] == "REVISION_CONFLICT"

        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        rev = table["schema_revision"]
        assert any(col["name"] == "note" for col in table["columns"])

        assert c.post(f"{base}/items/rows", json={"values": {"name": "c"}}).status_code == 200
        row3 = c.get("/debug/db/tables/items?db=business").json()["data"]["edits"][2]
        bad_delete = c.request("DELETE", f"{base}/items/rows/3", params={"revision": "stale"})
        assert bad_delete.status_code == 409
        assert c.request("DELETE", f"{base}/items/rows/3", params={"revision": row3["revision"]}).json()["data"]["deleted"] == 1

        # Column add / rename / alter / drop, preserving rowid and indexes.
        _raw_sql(c, "CREATE INDEX idx_items_qty ON items(qty)")
        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        rev = table["schema_revision"]
        add = c.post(f"{base}/items/columns", json={
            "column": {"name": "opt", "type": "TEXT"}, "schema_revision": rev})
        assert add.status_code == 200, add.text
        rev = add.json()["data"]["schema_revision"]

        rename = c.patch(f"{base}/items/columns/note", json={"name": "memo", "schema_revision": rev})
        assert rename.status_code == 200, rename.text
        rev = rename.json()["data"]["schema_revision"]

        alter = c.patch(f"{base}/items/columns/qty", json={
            "type": "REAL", "notnull": True, "default": 0, "schema_revision": rev})
        assert alter.status_code == 200, alter.text
        rev = alter.json()["data"]["schema_revision"]
        assert alter.json()["data"]["column"] == "qty"

        alter2 = c.patch(f"{base}/items/columns/memo", json={
            "name": "note2", "type": "TEXT", "default": "n/a", "schema_revision": rev})
        assert alter2.status_code == 200, alter2.text
        rev = alter2.json()["data"]["schema_revision"]

        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        cols = {col["name"]: col for col in table["columns"]}
        assert cols["qty"]["type"] == "REAL" and cols["qty"]["notnull"] is True
        assert cols["qty"]["default"] == "0"
        assert "note2" in cols and "note" not in cols and "memo" not in cols
        assert cols["note2"]["default"] == "'n/a'"
        assert table["rows"][0] == [1, "a", 5.0, None, None]
        assert c.get("/debug/db/tables/items?db=business").json()["data"]["edits"][0]["row_id"] == "1"

        dumped = sqlite3.connect(str(Path(c.app.state.engine.settings.business_db_path)))
        rowids = [r[0] for r in dumped.execute("SELECT rowid FROM items ORDER BY rowid")]
        indexes = [r[0] for r in dumped.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='items'")]
        dumped.close()
        assert rowids == [1, 2] and "idx_items_qty" in indexes

        inserted = c.post(f"{base}/items/rows", json={"values": {"name": "default-qty"}})
        assert inserted.status_code == 200, inserted.text
        assert inserted.json()["data"]["row_id"] == "3"

        # NOT NULL tightening against existing NULL values is rejected.
        row = c.get("/debug/db/tables/items?db=business").json()["data"]
        tighten = c.patch(f"{base}/items/columns/opt", json={"notnull": True, "schema_revision": row["schema_revision"]})
        assert tighten.status_code == 400 and "NULL" in tighten.json()["error"]["message"]

        drop_col = c.request("DELETE", f"{base}/items/columns/note2",
                             params={"schema_revision": row["schema_revision"]})
        assert drop_col.status_code == 200, drop_col.text
        rev = drop_col.json()["data"]["schema_revision"]
        assert "note2" not in [col["name"] for col in c.get("/debug/db/tables/items?db=business").json()["data"]["columns"]]

        # Batch delete requires every revision to match.
        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        edits = table["edits"]
        batch_bad = c.post(f"{base}/items/rows/delete", json={"rows": [
            {"row_id": edits[0]["row_id"], "revision": edits[0]["revision"]},
            {"row_id": edits[1]["row_id"], "revision": "stale"},
        ]})
        assert batch_bad.status_code == 409
        assert len(c.get("/debug/db/tables/items?db=business").json()["data"]["rows"]) == len(edits)
        batch_ok = c.post(f"{base}/items/rows/delete", json={"rows": [
            {"row_id": edits[0]["row_id"], "revision": edits[0]["revision"]},
        ]})
        assert batch_ok.status_code == 200 and batch_ok.json()["data"]["deleted"] == 1

        # Table rename and drop.
        table = c.get("/debug/db/tables/items?db=business").json()["data"]
        rename_table = c.patch(f"{base}/items", json={"name": "items2", "schema_revision": table["schema_revision"]})
        assert rename_table.status_code == 200, rename_table.text
        assert c.get("/debug/db/tables/items?db=business").status_code == 404
        table2 = c.get("/debug/db/tables/items2?db=business")
        assert table2.status_code == 200
        dropped = c.request("DELETE", f"{base}/items2",
                            params={"schema_revision": table2.json()["data"]["schema_revision"]})
        assert dropped.status_code == 200 and dropped.json()["data"]["dropped"] is True
        assert c.get("/debug/db/tables?db=business").json()["data"]["tables"] == []


def test_business_rest_rejects_internal_and_unsupported_tables(settings_factory):
    with _business_client(settings_factory) as c:
        base = "/debug/db/business/tables"
        _raw_sql(
            c,
            "CREATE TABLE stream_sessions (id INTEGER PRIMARY KEY, x TEXT)",
            "CREATE TABLE tagged (id INTEGER PRIMARY KEY, name TEXT UNIQUE)",
            "CREATE TABLE parent (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))",
            "CREATE TABLE plain (id INTEGER PRIMARY KEY, name TEXT, qty INTEGER)",
            "INSERT INTO plain (name, qty) VALUES ('a', 1), ('b', NULL)",
        )
        listed = {t["name"] for t in c.get("/debug/db/tables?db=business").json()["data"]["tables"]}
        assert "stream_sessions" not in listed
        assert {"tagged", "parent", "child", "plain"} <= listed
        assert c.post(f"{base}/stream_sessions/rows", json={"values": {"x": "1"}}).status_code == 400
        assert c.request("DELETE", f"{base}/stream_sessions", params={"schema_revision": "x"}).status_code == 400

        plain = c.get("/debug/db/tables/plain?db=business").json()["data"]
        rev = plain["schema_revision"]
        assert c.patch(f"{base}/plain/columns/name", json={"type": "INTEGER", "schema_revision": rev}).status_code == 200

        # set-up a fresh table for the rejection cases below
        assert c.post(base, json={"name": "target", "columns": [{"name": "v", "type": "TEXT"}]}).status_code == 200
        _raw_sql(c, "CREATE TABLE ref_target (id INTEGER PRIMARY KEY)",
                 "CREATE TABLE ref_child (id INTEGER PRIMARY KEY, target_id INTEGER REFERENCES ref_target(id))")

        for table, column, payload in [
            ("tagged", "name", {"type": "INTEGER"}),
            ("parent", "name", {"type": "INTEGER"}),
            ("target", "v", {"type": "INTEGER"}),
        ]:
            data = c.get(f"/debug/db/tables/{table}?db=business").json()["data"]
            body = {"schema_revision": data["schema_revision"], **payload}
            r = c.patch(f"{base}/{table}/columns/{column}", json=body)
            if table == "target":
                # no index/FK/constraint: the alter succeeds
                assert r.status_code == 200, r.text
            else:
                assert r.status_code == 400, (table, r.text)

        ref = c.get("/debug/db/tables/ref_target?db=business").json()["data"]
        blocked = c.patch(f"{base}/ref_target/columns/id", json={"type": "REAL", "schema_revision": ref["schema_revision"]})
        assert blocked.status_code == 400
        child = c.get("/debug/db/tables/child?db=business").json()["data"]
        own_fk = c.patch(f"{base}/child/columns/parent_id", json={"type": "TEXT", "schema_revision": child["schema_revision"]})
        assert own_fk.status_code == 400

        plain = c.get("/debug/db/tables/plain?db=business").json()["data"]
        tighten = c.patch(f"{base}/plain/columns/qty", json={"notnull": True, "schema_revision": plain["schema_revision"]})
        assert tighten.status_code == 400 and "NULL" in tighten.json()["error"]["message"]
