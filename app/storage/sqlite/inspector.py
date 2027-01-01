"""SQLite read-only inspection for the two supported stores."""
import sqlite3
from . import debug_editor
import time
from pathlib import Path
from typing import Any

from app.core.errors import (
    DEBUG_DB_ERROR,
    DEBUG_DB_NOT_FOUND,
    DEBUG_QUERY_REJECTED,
    DEBUG_TABLE_NOT_FOUND,
    INVALID_REQUEST,
    EngineError,
)

ALLOWED_DBS = ("engine", "business")
MAX_QUERY_ROWS = 500
MAX_TABLE_PAGE_SIZE = 200
MAX_SQL_LENGTH = 20000
_READONLY_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
}


def _db_path(settings: Any, db: str) -> str:
    if db not in ALLOWED_DBS:
        raise EngineError(
            INVALID_REQUEST,
            "Query parameter 'db' must be 'engine' or 'business'",
            details=[{"field": "db", "allowed": list(ALLOWED_DBS), "value": db}],
        )
    return settings.engine_db_path if db == "engine" else settings.business_db_path


def _connect_ro(path: str, *, authorizer: bool = False) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise EngineError(DEBUG_DB_ERROR, f"Unable to open database read-only: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.Error:
        pass
    if authorizer:
        conn.set_authorizer(_authorizer)
    return conn


def _authorizer(action: int, arg1: Any, arg2: Any, db_name: Any, trigger: Any) -> int:
    if (arg1 or "").lower() in ("stream_sessions","stream_events","dc_bundle_receipts","bundle_plans","bundle_operations"):
        return sqlite3.SQLITE_DENY
    if action in _READONLY_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _serialize(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _strip_leading_comments(sql: str) -> str:
    s = sql.lstrip()
    while True:
        if s.startswith("--"):
            idx = s.find("\n")
            s = "" if idx < 0 else s[idx + 1:].lstrip()
            continue
        if s.startswith("/*"):
            idx = s.find("*/")
            s = "" if idx < 0 else s[idx + 2:].lstrip()
            continue
        break
    return s


def _require_readonly_select(sql: Any) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise EngineError(DEBUG_QUERY_REJECTED, "SQL is required", details=[{"field": "sql"}])
    if len(sql) > MAX_SQL_LENGTH:
        raise EngineError(
            DEBUG_QUERY_REJECTED,
            f"SQL must be at most {MAX_SQL_LENGTH} characters",
            details=[{"field": "sql", "max_length": MAX_SQL_LENGTH}],
        )
    head = _strip_leading_comments(sql)
    first = head.split(None, 1)[0].upper() if head else ""
    if first not in ("SELECT", "WITH", "EXPLAIN"):
        raise EngineError(
            DEBUG_QUERY_REJECTED,
            "Only read-only SELECT / WITH / EXPLAIN statements are allowed",
            details=[{"field": "sql", "first_keyword": first or None, "allowed": ["SELECT", "WITH", "EXPLAIN"]}],
        )
    return head


def list_tables(settings: Any, db: str) -> dict:
    path = _db_path(settings, db)
    p = Path(path)
    if not p.exists():
        return {"db": db, "path": str(p), "exists": False, "tables": []}
    try:
        conn = _connect_ro(path)
    except EngineError:
        raise
    try:
        rows = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        tables = []
        for r in rows:
            name = r["name"]
            if name.lower() in ("stream_sessions","stream_events","dc_bundle_receipts","bundle_plans","bundle_operations"):
                continue
            try:
                count = conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(name)}").fetchone()[0]
            except sqlite3.Error:
                count = None
            tables.append({"name": name, "type": r["type"], "rows": int(count) if count is not None else None})
        return {"db": db, "path": str(p), "exists": True, "tables": tables}
    except sqlite3.Error as exc:
        raise EngineError(DEBUG_DB_ERROR, f"Failed to inspect database: {exc}") from exc
    finally:
        conn.close()


def get_table(settings: Any, db: str, table: str, page: int, page_size: int) -> dict:
    if table.lower() in ("stream_sessions","stream_events","dc_bundle_receipts","bundle_plans","bundle_operations"):
        raise EngineError(DEBUG_DB_NOT_FOUND, "Unavailable table")
    path = _db_path(settings, db)
    p = Path(path)
    if not p.exists():
        raise EngineError(DEBUG_DB_NOT_FOUND, f"Database '{db}' does not exist: {p}", details=[{"db": db}])
    try:
        conn = _connect_ro(path)
    except EngineError:
        raise
    try:
        meta = conn.execute(
            "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') AND name = ? AND name NOT LIKE 'sqlite_%'",
            (table,),
        ).fetchone()
        if meta is None:
            raise EngineError(
                DEBUG_TABLE_NOT_FOUND,
                f"Table not found in {db} database: {table}",
                details=[{"db": db, "table": table}],
            )
        quoted = _quote_ident(table)
        col_rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
        columns = [{
            "cid": int(c["cid"]),
            "name": c["name"],
            "type": c["type"] or "",
            "notnull": bool(c["notnull"]),
            "default": c["dflt_value"],
            "pk": bool(c["pk"]),
        } for c in col_rows]
        index_rows = conn.execute(f"PRAGMA index_list({quoted})").fetchall()
        indexes = [{
            "name": i["name"],
            "unique": bool(i["unique"]),
            "origin": i["origin"],
            "partial": bool(i["partial"]) if "partial" in i.keys() else False,
        } for i in index_rows]
        total = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
        offset = (page - 1) * page_size
        key = debug_editor.locator(conn, table) if debug_editor.enabled(settings, db) else None
        prefix = f"{key}, " if key else ""
        try:
            cur = conn.execute(f"SELECT {prefix}* FROM {quoted} ORDER BY {key or 'rowid'} LIMIT ? OFFSET ?", (page_size, offset))
        except sqlite3.OperationalError:
            cur = conn.execute(f"SELECT * FROM {quoted} LIMIT ? OFFSET ?", (page_size, offset))
        col_names = [d[0] for d in (cur.description or [])]
        records = cur.fetchall()
        edits = []
        if key:
            col_names = col_names[1:]
            edits = [{"row_id": str(r[0]), "revision": debug_editor.revision(meta["sql"], r),
                      "binary": [i for i, v in enumerate(r[1:]) if isinstance(v, bytes)]} for r in records]
        rows = [[_serialize(v) for v in r[int(bool(key)):]] for r in records]
        return {
            "db": db,
            "path": str(p),
            "editable": bool(key),
            "edits": edits,
            "table": table,
            "type": meta["type"],
            "total": total,
            "page": page,
            "page_size": page_size,
            "columns": columns,
            "column_names": col_names,
            "indexes": indexes,
            "rows": rows,
            "sql": meta["sql"],
            "schema_revision": debug_editor.schema_revision(meta["sql"]),
        }
    except EngineError:
        raise
    except sqlite3.Error as exc:
        raise EngineError(DEBUG_DB_ERROR, f"Failed to read table '{table}': {exc}") from exc
    finally:
        conn.close()


def run_query(settings: Any, db: str, sql: Any, params: Any, limit: Any) -> dict:
    path = _db_path(settings, db)
    p = Path(path)
    if not p.exists():
        raise EngineError(DEBUG_DB_NOT_FOUND, f"Database '{db}' does not exist: {p}", details=[{"db": db}])
    head = _require_readonly_select(sql)
    if limit is None:
        row_limit = 100
    else:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise EngineError(DEBUG_QUERY_REJECTED, "'limit' must be an integer between 1 and 500", details=[{"field": "limit"}])
        if limit < 1 or limit > MAX_QUERY_ROWS:
            raise EngineError(
                DEBUG_QUERY_REJECTED,
                f"'limit' must be between 1 and {MAX_QUERY_ROWS}",
                details=[{"field": "limit", "min": 1, "max": MAX_QUERY_ROWS, "value": limit}],
            )
        row_limit = limit
    query_params: Any = None
    if params is not None:
        if isinstance(params, list):
            query_params = tuple(params)
        elif isinstance(params, dict):
            query_params = dict(params)
        else:
            raise EngineError(DEBUG_QUERY_REJECTED, "'params' must be a JSON array (positional) or object (named)", details=[{"field": "params"}])
    started = time.perf_counter()
    try:
        conn = _connect_ro(path, authorizer=True)
    except EngineError:
        raise
    try:
        cur = conn.execute(head, query_params) if query_params is not None else conn.execute(head)
        col_names = [d[0] for d in (cur.description or [])]
        fetched = cur.fetchmany(row_limit + 1)
        truncated = len(fetched) > row_limit
        fetched = fetched[:row_limit]
        rows = [[_serialize(v) for v in tuple(r)] for r in fetched]
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "db": db,
            "columns": col_names,
            "rows": rows,
            "row_count": len(rows),
            "limit": row_limit,
            "truncated": truncated,
            "duration_ms": elapsed_ms,
        }
    except sqlite3.ProgrammingError as exc:
        raise EngineError(DEBUG_QUERY_REJECTED, f"SQL rejected: {exc}", details=[{"field": "sql", "error": str(exc)}]) from exc
    except sqlite3.DatabaseError as exc:
        msg = str(exc)
        if "not authorized" in msg.lower():
            raise EngineError(
                DEBUG_QUERY_REJECTED,
                "Only read-only SELECT queries are allowed",
                details=[{"field": "sql", "error": msg}],
            ) from exc
        raise EngineError(DEBUG_QUERY_REJECTED, f"SQL error: {msg}", details=[{"field": "sql", "error": msg}]) from exc
    except sqlite3.Error as exc:
        raise EngineError(DEBUG_DB_ERROR, f"Database error: {exc}") from exc
    finally:
        conn.close()
