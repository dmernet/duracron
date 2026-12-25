"""Narrow, opt-in mutations for the debugger's business database."""
import hashlib
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from app.core.errors import DEBUG_DB_API_DISABLED, INVALID_REQUEST, REVISION_CONFLICT, EngineError


def enabled(settings, db):
    if db != "business" or not settings.debug_db_api or not settings.debug_db_write:
        return False
    try:
        return not Path(settings.business_db_path).samefile(settings.engine_db_path)
    except OSError:
        return False


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def locator(conn, table):
    meta = conn.execute(
        "SELECT type, wr FROM pragma_table_list WHERE schema='main' AND name=?", (table,)
    ).fetchone()
    if not meta or meta[0] != "table" or meta[1] or table.lower().startswith("sqlite_"):
        return None
    names = {r[1].lower() for r in conn.execute(f"PRAGMA table_xinfo({quote(table)})")}
    return next((key for key in ("rowid", "_rowid_", "oid") if key not in names), None)


def revision(schema, row):
    return hashlib.sha256(repr((schema, tuple(row))).encode()).hexdigest()


def new_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[^\W\d]\w{0,127}", name) or name.lower().startswith("sqlite_"):
        raise EngineError(INVALID_REQUEST, "Use letters, digits and underscores. Start with a letter or underscore.")
    return quote(name)


def definition(field):
    if not isinstance(field, dict) or field.get("type") not in ("TEXT", "INTEGER", "REAL", "NUMERIC"):
        raise EngineError(INVALID_REQUEST, "Invalid column type")
    return new_name(field.get("name")) + " " + field["type"]


def mutate(settings, body):
    if not enabled(settings, body.get("db")):
        raise EngineError(DEBUG_DB_API_DISABLED, "Business database editing is disabled")
    path = Path(settings.business_db_path).resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            from app.storage.business import protect_internal
            conn.set_authorizer(protect_internal)
            _apply(conn, body)
    except (sqlite3.Error, OverflowError) as exc:
        raise EngineError(INVALID_REQUEST, f"Cannot save changes: {exc}") from exc
    return {"table": body["table"], "action": body["action"]}


def _apply(conn, body):
    table, action = body.get("table"), body.get("action")
    if action == "create":
        fields = body.get("columns")
        if not isinstance(fields, list):
            raise EngineError(INVALID_REQUEST, "Expected a list of columns")
        definitions = ["id INTEGER PRIMARY KEY", *map(definition, fields)]
        conn.execute(f"CREATE TABLE {new_name(table)} ({', '.join(definitions)})")
        return

    if not isinstance(table, str) or not (key := locator(conn, table)):
        raise EngineError(INVALID_REQUEST, "Select an editable business table")
    target = quote(table)
    if action == "add_column":
        conn.execute(f"ALTER TABLE {target} ADD COLUMN {definition(body.get('column'))}")
        return

    values = body.get("values")
    if action not in ("insert", "update") or not isinstance(values, dict):
        raise EngineError(INVALID_REQUEST, "Expected insert or update with field values")
    allowed = {r[1] for r in conn.execute(f"PRAGMA table_info({target})")
               if (action == "insert" or not r[5]) and r[2].upper() != "BLOB"}
    for name, value in values.items():
        if name not in allowed or (value is not None and type(value) not in (str, int, float)):
            raise EngineError(INVALID_REQUEST, f"Invalid field or value: {name}")
        if isinstance(value, float) and not math.isfinite(value):
            raise EngineError(INVALID_REQUEST, "Expected a finite number")
    params = list(values.values())
    if action == "insert":
        clause = "DEFAULT VALUES"
        if values:
            clause = f"({', '.join(map(quote, values))}) VALUES ({', '.join('?' for _ in values)})"
        conn.execute(f"INSERT INTO {target} {clause}", params)
        return

    row_id = body.get("row_id")
    if not values or not isinstance(row_id, str) or not re.fullmatch(r"-?\d{1,19}", row_id):
        raise EngineError(INVALID_REQUEST, "Expected a row identifier and changes")
    schema = conn.execute("SELECT sql FROM sqlite_master WHERE name=? AND type='table'", (table,)).fetchone()[0]
    row = conn.execute(f"SELECT {key}, * FROM {target} WHERE {key}=?", (row_id,)).fetchone()
    if row is None or revision(schema, row) != body.get("revision"):
        raise EngineError(REVISION_CONFLICT, "Row or schema changed. Refresh the table and retry.")
    assignments = ", ".join(f"{quote(name)}=?" for name in values)
    conn.execute(f"UPDATE {target} SET {assignments} WHERE {key}=?", [*params, row_id])
