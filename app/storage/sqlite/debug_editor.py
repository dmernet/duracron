"""Narrow, opt-in mutations for the business database."""
import hashlib
import math
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.core.errors import (
    DEBUG_DB_API_DISABLED,
    DEBUG_DB_NOT_FOUND,
    DEBUG_TABLE_NOT_FOUND,
    INVALID_REQUEST,
    REVISION_CONFLICT,
    EngineError,
)

HIDDEN_TABLES = frozenset({
    "stream_sessions", "stream_events", "dc_bundle_receipts", "bundle_plans", "bundle_operations",
})
_TYPES = ("TEXT", "INTEGER", "REAL", "NUMERIC")
_IDENT = re.compile(r"[^\W\d]\w{0,127}")
_ROW_ID = re.compile(r"-?\d{1,19}")
_COLUMN_KEYS = ("name", "type", "notnull", "default")
_REBUILD_UNSUPPORTED = re.compile(
    r"\b(CHECK|COLLATE|REFERENCES|GENERATED|AUTOINCREMENT|UNIQUE|WITHOUT\s+ROWID|STRICT)\b",
    re.IGNORECASE,
)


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


def schema_revision(sql):
    return hashlib.sha256((sql or "").encode("utf-8")).hexdigest()


def new_name(name):
    if not isinstance(name, str) or not _IDENT.fullmatch(name) or name.lower().startswith("sqlite_"):
        raise EngineError(INVALID_REQUEST, "Use letters, digits and underscores. Start with a letter or underscore.")
    return quote(name)


def _valid_name(name):
    new_name(name)
    return name


def _default_sql(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EngineError(INVALID_REQUEST, "Expected a finite number")
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise EngineError(INVALID_REQUEST, "Default value must be a number, a string, or null")


def definition(field):
    if not isinstance(field, dict) or field.get("type") not in _TYPES:
        raise EngineError(INVALID_REQUEST, "Invalid column type", details=[{"allowed": list(_TYPES)}])
    sql = new_name(field.get("name")) + " " + field["type"]
    if "notnull" in field:
        if not isinstance(field["notnull"], bool):
            raise EngineError(INVALID_REQUEST, "Field 'notnull' must be true or false")
        if field["notnull"]:
            sql += " NOT NULL"
    if "default" in field:
        default_sql = _default_sql(field["default"])
        if default_sql is not None:
            sql += " DEFAULT " + default_sql
    return sql


@contextmanager
def _write_connection(settings):
    if not enabled(settings, "business"):
        raise EngineError(DEBUG_DB_API_DISABLED, "Business database editing is disabled")
    path = Path(settings.business_db_path).resolve()
    if not path.exists():
        raise EngineError(DEBUG_DB_NOT_FOUND, f"Database 'business' does not exist: {path}", details=[{"db": "business"}])
    conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        from app.storage.business import protect_internal
        conn.set_authorizer(protect_internal)
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    except (sqlite3.Error, OverflowError) as exc:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise EngineError(INVALID_REQUEST, f"Cannot save changes: {exc}") from exc
    finally:
        conn.close()


def _schema_of(conn, table):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if row is None:
        raise EngineError(DEBUG_TABLE_NOT_FOUND, f"Table not found in business database: {table}", details=[{"table": table}])
    return row[0] or ""


def _table_meta(conn, table):
    if not isinstance(table, str) or not table:
        raise EngineError(INVALID_REQUEST, "Field 'table' must be a non-empty string", details=[{"field": "table"}])
    row = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if row is None:
        raise EngineError(DEBUG_TABLE_NOT_FOUND, f"Table not found in business database: {table}", details=[{"table": table}])
    return row[0], row[1] or ""


def _editable_table(conn, table):
    if not isinstance(table, str) or not table:
        raise EngineError(INVALID_REQUEST, "Select an editable business table")
    lowered = table.lower()
    if lowered in HIDDEN_TABLES or lowered.startswith(("sqlite_", "dc_bundle_")):
        raise EngineError(INVALID_REQUEST, f"Table is not editable: {table}", details=[{"table": table}])
    name, sql = _table_meta(conn, table)
    key = locator(conn, name)
    if not key:
        raise EngineError(INVALID_REQUEST, "Select an editable business table", details=[{"table": table}])
    return name, sql, key


def _check_schema(sql, schema_rev):
    if not isinstance(schema_rev, str) or not schema_rev:
        raise EngineError(INVALID_REQUEST, "Field 'schema_revision' is required for schema changes",
                          details=[{"field": "schema_revision"}])
    current = schema_revision(sql)
    if schema_rev != current:
        raise EngineError(REVISION_CONFLICT, "Table schema changed. Refresh and retry.",
                          details=[{"schema_revision": current}])


def _column_rows(conn, table):
    rows = conn.execute(f"PRAGMA table_info({quote(table)})").fetchall()
    return [dict(cid=r[0], name=r[1], type=r[2] or "", notnull=bool(r[3]), default=r[4], pk=int(r[5])) for r in rows]


def _column_names(conn, table):
    return [r["name"] for r in _column_rows(conn, table)]


def _find_column(conn, table, column):
    if not isinstance(column, str) or not column:
        raise EngineError(INVALID_REQUEST, "Field 'column' must be a non-empty string", details=[{"field": "column"}])
    for name in _column_names(conn, table):
        if name.lower() == column.lower():
            return name
    raise EngineError(INVALID_REQUEST, f"Column not found: {column}", details=[{"table": table, "column": column}])


def _validate_values(conn, table, values, *, insert):
    if not isinstance(values, dict):
        raise EngineError(INVALID_REQUEST, "Expected insert or update with field values")
    columns = _column_rows(conn, table)
    allowed = {c["name"] for c in columns if (insert or not c["pk"]) and c["type"].upper() != "BLOB"}
    for name, value in values.items():
        if name not in allowed or (value is not None and type(value) not in (str, int, float)):
            raise EngineError(INVALID_REQUEST, f"Invalid field or value: {name}")
        if isinstance(value, float) and not math.isfinite(value):
            raise EngineError(INVALID_REQUEST, "Expected a finite number")
    return values


def _row_token(conn, table, key, schema_sql, row_id):
    row = conn.execute(f"SELECT {key}, * FROM {quote(table)} WHERE {key}=?", (row_id,)).fetchone()
    if row is None:
        return None
    return {
        "row_id": str(row[0]),
        "revision": revision(schema_sql, row),
        "binary": [i for i, value in enumerate(row[1:]) if isinstance(value, bytes)],
    }


# ---------------------------------------------------------------------------
# Schema operations
# ---------------------------------------------------------------------------

def _create_table(conn, name, columns):
    raw = _valid_name(name)
    if not isinstance(columns, list):
        raise EngineError(INVALID_REQUEST, "Expected a list of columns")
    definitions = ["id INTEGER PRIMARY KEY"]
    seen = {"id"}
    for field in columns:
        definitions.append(definition(field))
        column_name = field["name"]
        if column_name.lower() in seen:
            raise EngineError(INVALID_REQUEST, f"Duplicate column: {column_name}", details=[{"column": column_name}])
        seen.add(column_name.lower())
    existing = conn.execute("SELECT type FROM sqlite_master WHERE lower(name)=lower(?)", (raw,)).fetchone()
    if existing is not None:
        raise EngineError(INVALID_REQUEST, f"Table, view or index already exists: {raw}", details=[{"table": raw}])
    conn.execute(f"CREATE TABLE {quote(raw)} ({', '.join(definitions)})")
    return {"table": raw, "columns": [f["name"] for f in columns], "schema_revision": schema_revision(_schema_of(conn, raw))}


def _rename_table(conn, table, new_table, schema_rev=None, *, check_schema=True):
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)
    target = _valid_name(new_table)
    if target.lower() == name.lower():
        raise EngineError(INVALID_REQUEST, "New table name must differ from the current name")
    existing = conn.execute("SELECT type FROM sqlite_master WHERE lower(name)=lower(?)", (target,)).fetchone()
    if existing is not None:
        raise EngineError(INVALID_REQUEST, f"Object already exists: {target}", details=[{"table": target}])
    conn.execute(f"ALTER TABLE {quote(name)} RENAME TO {quote(target)}")
    return {
        "table": target,
        "previous_table": name,
        "schema_revision": schema_revision(_schema_of(conn, target)),
    }


def _drop_table(conn, table, schema_rev=None, *, check_schema=True):
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)
    conn.execute(f"DROP TABLE {quote(name)}")
    return {"table": name, "dropped": True}


def _add_column(conn, table, field, schema_rev=None, *, check_schema=True):
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)
    column_sql = definition(field)
    column_name = field["name"]
    if column_name.lower() in {c.lower() for c in _column_names(conn, name)}:
        raise EngineError(INVALID_REQUEST, f"Column already exists: {column_name}", details=[{"column": column_name}])
    conn.execute(f"ALTER TABLE {quote(name)} ADD COLUMN {column_sql}")
    return {
        "table": name,
        "column": column_name,
        "schema_revision": schema_revision(_schema_of(conn, name)),
    }


def _rename_column(conn, table, column, new_column, schema_rev=None, *, check_schema=True):
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)
    actual = _find_column(conn, name, column)
    target = _valid_name(new_column)
    if target.lower() == actual.lower():
        raise EngineError(INVALID_REQUEST, "New column name must differ from the current name")
    if target.lower() in {c.lower() for c in _column_names(conn, name)}:
        raise EngineError(INVALID_REQUEST, f"Column already exists: {target}", details=[{"column": target}])
    if target.lower() == key.lower():
        raise EngineError(INVALID_REQUEST, f"Reserved column name: {target}")
    conn.execute(f"ALTER TABLE {quote(name)} RENAME COLUMN {quote(actual)} TO {quote(target)}")
    return {
        "table": name,
        "column": target,
        "previous_column": actual,
        "schema_revision": schema_revision(_schema_of(conn, name)),
    }


def _drop_column(conn, table, column, schema_rev=None, *, check_schema=True):
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)
    actual = _find_column(conn, name, column)
    conn.execute(f"ALTER TABLE {quote(name)} DROP COLUMN {quote(actual)}")
    return {
        "table": name,
        "column": actual,
        "dropped": True,
        "schema_revision": schema_revision(_schema_of(conn, name)),
    }


def _incoming_fk(conn, table):
    target = table.lower()
    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        other = row[0]
        if other.lower() == target:
            continue
        for fk in conn.execute(f"PRAGMA foreign_key_list({quote(other)})").fetchall():
            if fk[2] and fk[2].lower() == target:
                return other
    return None


def _xinfo_rows(conn, table):
    rows = conn.execute(f"PRAGMA table_xinfo({quote(table)})").fetchall()
    return [dict(cid=r[0], name=r[1], type=r[2] or "", notnull=bool(r[3]), default=r[4],
                 pk=int(r[5]), hidden=int(r[6])) for r in rows]


def _alter_column(conn, table, column, changes, schema_rev=None, *, check_schema=True):
    if not isinstance(changes, dict):
        raise EngineError(INVALID_REQUEST, "Expected column properties to change")
    unknown = set(changes) - set(_COLUMN_KEYS)
    if unknown or not any(k in changes for k in _COLUMN_KEYS):
        raise EngineError(INVALID_REQUEST, "Expected new column name, type, notnull or default")
    name, sql, key = _editable_table(conn, table)
    if check_schema:
        _check_schema(sql, schema_rev)

    actual = _find_column(conn, name, column)
    rows = _xinfo_rows(conn, name)
    target = next(r for r in rows if r["name"] == actual)

    if "type" in changes:
        if changes["type"] not in _TYPES:
            raise EngineError(INVALID_REQUEST, "Invalid column type", details=[{"allowed": list(_TYPES)}])
        new_type = changes["type"]
    else:
        new_type = target["type"]

    new_notnull = changes.get("notnull", target["notnull"])
    if not isinstance(new_notnull, bool):
        raise EngineError(INVALID_REQUEST, "Field 'notnull' must be true or false")

    default_change = "default" in changes
    new_default_sql = _default_sql(changes.get("default")) if default_change else None

    target_name = _valid_name(changes["name"]) if "name" in changes else target["name"]
    rename_needed = target_name != target["name"]
    other_changes = new_type != target["type"] or new_notnull != target["notnull"] or default_change

    if not rename_needed and not other_changes:
        return {"table": name, "column": actual, "schema_revision": schema_revision(sql)}

    if rename_needed:
        if target_name.lower() in {r["name"].lower() for r in rows if r["name"] != target["name"]}:
            raise EngineError(INVALID_REQUEST, f"Column already exists: {target_name}",
                              details=[{"column": target_name}])
        if target_name.lower() == key.lower():
            raise EngineError(INVALID_REQUEST, f"Reserved column name: {target_name}")
        if not other_changes:
            conn.execute(f"ALTER TABLE {quote(name)} RENAME COLUMN {quote(actual)} TO {quote(target_name)}")
            return {
                "table": name,
                "column": target_name,
                "previous_column": actual,
                "schema_revision": schema_revision(_schema_of(conn, name)),
            }

    # Rebuilding the table needs a plain rowid table whose schema we can recreate.
    if any(r["hidden"] for r in rows):
        raise EngineError(INVALID_REQUEST, "Cannot alter columns of a table with generated or hidden columns")
    meta = conn.execute("SELECT wr, strict FROM pragma_table_list WHERE schema='main' AND name=?", (name,)).fetchone()
    if meta and (meta[0] or meta[1]):
        raise EngineError(INVALID_REQUEST, "Cannot alter columns of WITHOUT ROWID or STRICT tables")
    if _REBUILD_UNSUPPORTED.search(sql):
        raise EngineError(INVALID_REQUEST,
                          "Cannot alter columns: table uses CHECK, COLLATE, UNIQUE, REFERENCES, AUTOINCREMENT or similar constraints")
    if conn.execute(f"PRAGMA foreign_key_list({quote(name)})").fetchall():
        raise EngineError(INVALID_REQUEST, "Cannot alter columns: table has foreign keys")
    other_ref = _incoming_fk(conn, name)
    if other_ref:
        raise EngineError(INVALID_REQUEST,
                          f"Cannot alter columns: table is referenced by foreign key in {other_ref}",
                          details=[{"table": name, "referenced_by": other_ref}])
    if new_notnull and not target["notnull"]:
        nulls = conn.execute(f"SELECT COUNT(*) FROM {quote(name)} WHERE {quote(actual)} IS NULL").fetchone()[0]
        if nulls:
            raise EngineError(INVALID_REQUEST, f"Column has {nulls} NULL value(s); cannot set NOT NULL",
                              details=[{"column": actual, "nulls": int(nulls)}])

    if rename_needed:
        conn.execute(f"ALTER TABLE {quote(name)} RENAME COLUMN {quote(actual)} TO {quote(target_name)}")
        actual = target_name
        sql = _schema_of(conn, name)
        rows = _xinfo_rows(conn, name)
        target = next(r for r in rows if r["name"] == actual)

    index_sql = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (name,)).fetchall()]
    trigger_sql = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND sql IS NOT NULL", (name,)).fetchall()]

    pk_entries = sorted((r for r in rows if r["pk"] > 0), key=lambda r: r["pk"])
    inline_pk = None
    if len(pk_entries) == 1:
        pk_row = pk_entries[0]
        pk_type = new_type if pk_row is target else pk_row["type"]
        if pk_type == "INTEGER":
            inline_pk = pk_row

    definitions = []
    for r in rows:
        part = quote(r["name"])
        if r is target:
            if new_type:
                part += " " + new_type
            if inline_pk is target:
                part += " PRIMARY KEY"
            if new_notnull:
                part += " NOT NULL"
            if default_change:
                if new_default_sql is not None:
                    part += " DEFAULT " + new_default_sql
            elif r["default"] is not None:
                part += " DEFAULT " + r["default"]
        else:
            if r["type"]:
                part += " " + r["type"]
            if inline_pk is r:
                part += " PRIMARY KEY"
            if r["notnull"]:
                part += " NOT NULL"
            if r["default"] is not None:
                part += " DEFAULT " + r["default"]
        definitions.append(part)
    if pk_entries and inline_pk is None:
        definitions.append("PRIMARY KEY (" + ", ".join(quote(r["name"]) for r in pk_entries) + ")")

    tmp = "__dc_tmp_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE lower(name)=lower(?)", (tmp,)).fetchone():
        raise EngineError(INVALID_REQUEST, "Temporary table name is already in use")
    conn.execute(f"CREATE TABLE {quote(tmp)} ({', '.join(definitions)})")
    src_cols = ", ".join(quote(r["name"]) for r in rows)
    conn.execute(
        f"INSERT INTO {quote(tmp)} ({key}, {src_cols}) "
        f"SELECT {key}, {src_cols} FROM {quote(name)}"
    )
    conn.execute(f"DROP TABLE {quote(name)}")
    conn.execute(f"ALTER TABLE {quote(tmp)} RENAME TO {quote(name)}")
    for statement in index_sql + trigger_sql:
        conn.execute(statement)
    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    if problems:
        raise EngineError(INVALID_REQUEST, "Foreign key check failed after altering the column")
    return {"table": name, "column": actual, "schema_revision": schema_revision(_schema_of(conn, name))}


# ---------------------------------------------------------------------------
# Row operations
# ---------------------------------------------------------------------------

def _insert_row(conn, table, values):
    name, sql, key = _editable_table(conn, table)
    values = _validate_values(conn, name, values, insert=True)
    if values:
        clause = f"({', '.join(quote(c) for c in values)}) VALUES ({', '.join('?' for _ in values)})"
    else:
        clause = "DEFAULT VALUES"
    cursor = conn.execute(f"INSERT INTO {quote(name)} {clause}", list(values.values()))
    token = _row_token(conn, name, key, sql, cursor.lastrowid)
    return {
        "table": name,
        "row_id": token["row_id"],
        "revision": token["revision"],
        "schema_revision": schema_revision(sql),
    }


def _update_row(conn, table, row_id, values, expected_revision):
    name, sql, key = _editable_table(conn, table)
    if not isinstance(values, dict) or not values:
        raise EngineError(INVALID_REQUEST, "Expected insert or update with field values")
    if not isinstance(row_id, str) or not _ROW_ID.fullmatch(row_id):
        raise EngineError(INVALID_REQUEST, "Expected a row identifier and changes")
    values = _validate_values(conn, name, values, insert=False)
    row = conn.execute(f"SELECT {key}, * FROM {quote(name)} WHERE {key}=?", (row_id,)).fetchone()
    if row is None or revision(sql, row) != expected_revision:
        raise EngineError(REVISION_CONFLICT, "Row or schema changed. Refresh the table and retry.")
    assignments = ", ".join(f"{quote(name)}=?" for name in values)
    conn.execute(f"UPDATE {quote(name)} SET {assignments} WHERE {key}=?", [*values.values(), row_id])
    token = _row_token(conn, name, key, sql, row_id)
    return {
        "table": name,
        "row_id": token["row_id"],
        "revision": token["revision"],
        "schema_revision": schema_revision(sql),
    }


def _delete_rows(conn, table, rows):
    name, sql, key = _editable_table(conn, table)
    if not isinstance(rows, list) or not rows:
        raise EngineError(INVALID_REQUEST, "Expected a non-empty list of rows")
    if len(rows) > 500:
        raise EngineError(INVALID_REQUEST, "At most 500 rows can be deleted at once")
    targets = []
    for item in rows:
        if not isinstance(item, dict):
            raise EngineError(INVALID_REQUEST, "Each row must include row_id and revision")
        row_id = item.get("row_id")
        expected = item.get("revision")
        if not isinstance(row_id, str) or not _ROW_ID.fullmatch(row_id) or not isinstance(expected, str) or not expected:
            raise EngineError(INVALID_REQUEST, "Each row must include row_id and revision")
        row = conn.execute(f"SELECT {key}, * FROM {quote(name)} WHERE {key}=?", (row_id,)).fetchone()
        if row is None or revision(sql, row) != expected:
            raise EngineError(REVISION_CONFLICT, "Row or schema changed. Refresh the table and retry.",
                              details=[{"row_id": row_id}])
        targets.append(row_id)
    if len(set(targets)) != len(targets):
        raise EngineError(INVALID_REQUEST, "Duplicate row identifiers")
    for row_id in targets:
        conn.execute(f"DELETE FROM {quote(name)} WHERE {key}=?", (row_id,))
    return {"table": name, "deleted": len(targets), "schema_revision": schema_revision(sql)}


# ---------------------------------------------------------------------------
# Public service API (used by the REST endpoints and the legacy /edit route)
# ---------------------------------------------------------------------------

def create_table(settings, name, columns):
    with _write_connection(settings) as conn:
        return _create_table(conn, name, columns)


def rename_table(settings, table, new_table, schema_rev):
    with _write_connection(settings) as conn:
        return _rename_table(conn, table, new_table, schema_rev)


def drop_table(settings, table, schema_rev):
    with _write_connection(settings) as conn:
        return _drop_table(conn, table, schema_rev)


def add_column(settings, table, column, schema_rev):
    with _write_connection(settings) as conn:
        return _add_column(conn, table, column, schema_rev)


def rename_column(settings, table, column, new_column, schema_rev):
    with _write_connection(settings) as conn:
        return _rename_column(conn, table, column, new_column, schema_rev)


def alter_column(settings, table, column, changes, schema_rev):
    with _write_connection(settings) as conn:
        return _alter_column(conn, table, column, changes, schema_rev)


def drop_column(settings, table, column, schema_rev):
    with _write_connection(settings) as conn:
        return _drop_column(conn, table, column, schema_rev)


def insert_row(settings, table, values):
    with _write_connection(settings) as conn:
        return _insert_row(conn, table, values)


def update_row(settings, table, row_id, values, expected_revision):
    with _write_connection(settings) as conn:
        return _update_row(conn, table, row_id, values, expected_revision)


def delete_rows(settings, table, rows):
    with _write_connection(settings) as conn:
        return _delete_rows(conn, table, rows)


def mutate(settings, body):
    """Legacy action-based entry point kept for the original /debug/db/business/edit route."""
    if not enabled(settings, body.get("db")):
        raise EngineError(DEBUG_DB_API_DISABLED, "Business database editing is disabled")
    action = body.get("action")
    with _write_connection(settings) as conn:
        if action == "create":
            _create_table(conn, body.get("table"), body.get("columns"))
        elif action == "add_column":
            _add_column(conn, body.get("table"), body.get("column"), check_schema=False)
        elif action == "insert":
            _insert_row(conn, body.get("table"), body.get("values"))
        elif action == "update":
            _update_row(conn, body.get("table"), body.get("row_id"), body.get("values"), body.get("revision"))
        else:
            raise EngineError(INVALID_REQUEST, "Expected insert or update with field values")
    return {"table": body.get("table"), "action": action}
