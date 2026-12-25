"""Declarative resource validation and SQLite planning on a disposable schema copy."""

from contextlib import contextmanager, suppress
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time

from app.core.errors import EngineError

KINDS = ("schemas", "seeds", "samples", "migrations")
RECEIPTS = "CREATE TABLE dc_bundle_receipts(operation_id TEXT PRIMARY KEY,plan_id TEXT UNIQUE,digest TEXT,committed_at REAL)"
DEFAULT_PLAN_TEMP_BYTES = 64 * 1024 * 1024


def row_bytes(row):
    total = 16
    for value in row:
        if isinstance(value, str):
            total += len(value.encode("utf-8"))
        elif isinstance(value, bytes):
            total += len(value)
        elif isinstance(value, (int, float)):
            total += 8
    return total


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def check(ok, msg="Invalid business resource"):
    if not ok:
        raise EngineError("BUNDLE_MANIFEST_INVALID", msg, http_status=422)


def ident(name):
    check(
        isinstance(name, str)
        and re.fullmatch("[a-z][a-z0-9_]{0,62}", name)
        and not name.startswith(("sqlite_", "duracron_", "dc_")),
        "Invalid identifier",
    )
    return '"' + name + '"'


def typed(c, v):
    if v is None:
        check(c.get("nullable", True) and not c.get("primary"))
        return
    kind = c["type"]
    check(
        (kind == "integer" and type(v) is int and -(2**63) <= v < 2**63)
        or (kind == "real" and type(v) in (int, float) and math.isfinite(v))
        or (kind == "text" and isinstance(v, str) and "\0" not in v)
        or (kind == "boolean" and type(v) is bool),
        "Invalid typed value",
    )
    return int(v) if kind == "boolean" else float(v) if kind == "real" else v


def column(c):
    check(isinstance(c, dict) and set(c) <= set("name type primary nullable default".split()))
    check(c.get("type") in ("text", "integer", "boolean", "real"))
    check(all(type(c.get(k, False)) is bool for k in ("primary", "nullable")))
    value = ident(c.get("name")) + " " + ("INTEGER" if c["type"] == "boolean" else c["type"].upper())
    if c.get("primary"):
        check(c["type"] in ("text", "integer") and not c.get("nullable"))
        value += " PRIMARY KEY NOT NULL"
    elif not c.get("nullable", True):
        value += " NOT NULL"
    if "default" in c:
        v = typed(c, c["default"])
        value += " DEFAULT " + (
            "NULL" if v is None else "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)
        )
    return value


def idx(table, i):
    check(isinstance(i, dict) and set(i) == {"name", "unique", "columns"} and type(i["unique"]) is bool)
    check(isinstance(i["columns"], list) and i["columns"] and len(set(i["columns"])) == len(i["columns"]))
    return (
        "CREATE "
        + ("UNIQUE " if i["unique"] else "")
        + "INDEX "
        + ident(i["name"])
        + " ON "
        + ident(table)
        + " ("
        + ",".join(map(ident, i["columns"]))
        + ")"
    )


def validate(kind, d):
    check(isinstance(d, dict) and isinstance(d.get("key"), str) and bool(d["key"]))
    if kind == "schemas":
        check(
            set(d) <= set("key table columns revision indexes".split())
            and type(d["revision"]) is int
            and d["revision"] > 0
        )
        ident(d["table"])
        check(isinstance(d["columns"], list) and isinstance(d.get("indexes", []), list))
        for c in d["columns"]:
            column(c)
        names = {c["name"] for c in d["columns"]}
        check(len(names) == len(d["columns"]) and sum(bool(c.get("primary")) for c in d["columns"]) == 1)
        for i in d.get("indexes", []):
            idx(d["table"], i)
            check(set(i["columns"]) <= names)
    elif kind == "migrations":
        check(
            set(d) == {"key", "schema", "from", "to", "operations"}
            and type(d["from"]) is int
            and type(d["to"]) is int
            and d["from"] >= 1
            and d["to"] == d["from"] + 1
            and isinstance(d["operations"], list)
            and d["operations"]
        )
        for op in d["operations"]:
            if op["op"] == "add_column":
                check(set(op) == {"op", "column"})
                c = op["column"]
                column(c)
                check(not c.get("primary") and (c.get("nullable", True) or c.get("default") is not None))
            else:
                check(set(op) == {"op", "index"} and op["op"] == "add_index")
                idx("target", op["index"])
    else:
        check(set(d) == {"key", "schema", "match", "rows"} and isinstance(d["match"], list) and d["match"])
        check(isinstance(d["rows"], list) and len(d["rows"]) <= 1000)
        for r in d["rows"]:
            check(
                isinstance(r, dict)
                and all(type(v) in (bool, str, float, int, type(None)) for v in r.values())
            )
            check(all(r.get(k) is not None for k in d["match"]))


def fingerprint(db, t):
    return digest(
        [
            list(row)
            for row in db.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE tbl_name=? ORDER BY type,name", (t,)
            )
        ]
    )


def structure(db, t):
    cols = [tuple(r)[1:] for r in db.execute("PRAGMA table_info(" + ident(t) + ")")]
    indexes = sorted(
        (r[1], r[2], [x[2] for x in db.execute("PRAGMA index_info(" + ident(r[1]) + ")")])
        for r in db.execute("PRAGMA index_list(" + ident(t) + ")")
        if r[3] == "c"
    )
    return cols, indexes


def install(db, s):
    db.execute("CREATE TABLE " + ident(s["table"]) + " (" + ",".join(map(column, s["columns"])) + ")")
    for i in s.get("indexes", []):
        db.execute(idx(s["table"], i))


def conflict(reason):
    raise EngineError("BUNDLE_IMPORT_CONFLICT", reason, http_status=409)


def simulate(db, docs, include, owners, history, pid):
    items, after, steps, seen = [], {}, [], set()
    schemas = {d["key"]: d for d in docs["schemas"]}

    def item(kind, key, action, **kw):
        items.append(dict(kind=kind, key=key, owner=pid, action=action, reason=action.upper(), **kw))

    for key, s in schemas.items():
        t = s["table"]
        owner = owners.get(key)
        old = owner["revision"] if owner else 0
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE lower(name)=?", (t,)).fetchone()
        if owner:
            if (
                not exists
                or t != owner["table_name"]
                or fingerprint(db, t) != owner["physical_hash"]
                or old > s["revision"]
            ):
                conflict("Schema drift or downgrade")
        elif exists:
            conflict("Table name unavailable")
        if not include["schemas"]:
            if (
                any(include[k] and any(d["schema"] == key for d in docs[k]) for k in ("seeds", "samples"))
                and old != s["revision"]
            ):
                conflict("Missing schema dependency")
            continue
        migrations = [m for m in docs["migrations"] if m["schema"] == key]
        by = {m["from"]: m for m in migrations}
        check(len(by) == len(migrations))
        for m in migrations:
            check(m["to"] <= s["revision"])
            if history.get((key, m["from"]), digest(m)) != digest(m):
                conflict("Changed migration")
            steps.append([key, m["from"], digest(m)])
        if not old:
            install(db, s)
        else:
            for rev in range(old, s["revision"]):
                if rev not in by:
                    conflict("Missing migration")
                for op in by[rev]["operations"]:
                    db.execute(
                        idx(t, op["index"])
                        if op["op"] == "add_index"
                        else "ALTER TABLE " + ident(t) + " ADD COLUMN " + column(op["column"])
                    )
        target = sqlite3.connect(":memory:")
        try:
            install(target, s)
            if structure(db, t) != structure(target, t):
                conflict("Migration differs from target")
        finally:
            target.close()
        after[key] = [t, s["revision"], fingerprint(db, t)]
        item(
            "schema",
            key,
            "create" if not old else "skip" if old == s["revision"] else "update",
            from_revision=old,
            to_revision=s["revision"],
            indexes=s.get("indexes", []),
        )
    total = 0
    for kind in ("seeds", "samples"):
        if not include[kind]:
            continue
        for d in docs[kind]:
            s = schemas[d["schema"]]
            fields = {c["name"]: c for c in s["columns"]}
            pk = next(k for k, c in fields.items() if c.get("primary"))
            keys = [[pk]] + [i["columns"] for i in s.get("indexes", []) if i["unique"]]
            check(d["match"] in keys)
            counts = dict(create=0, skip=0, conflict=0)
            bad = []
            for n, row in enumerate(d["rows"], 1):
                total += 1
                check(total <= 5000 and row.keys() <= fields.keys())
                check(
                    all(
                        k in row or ("default" in c or c.get("nullable", True)) and k != pk
                        for k, c in fields.items()
                    )
                )
                vals = {k: typed(fields[k], v) for k, v in row.items()}
                for ks in keys:
                    if all(vals.get(k) is not None for k in ks):
                        sig = (s["table"], tuple(ks), tuple(vals[k] for k in ks))
                        check(sig not in seen, "Duplicate selected key")
                        seen.add(sig)
                table = ident(s["table"])
                where = " AND ".join(ident(k) + "=?" for k in d["match"])
                found = db.execute(
                    "SELECT * FROM " + table + " WHERE " + where, [vals[k] for k in d["match"]]
                ).fetchone()
                if found:
                    if all(found[k] == v for k, v in vals.items()):
                        counts["skip"] += 1
                    else:
                        counts["conflict"] += 1
                        bad.append(n)
                else:
                    db.execute(
                        "INSERT INTO "
                        + table
                        + " ("
                        + ",".join(map(ident, vals))
                        + ") VALUES ("
                        + ",".join("?" for _ in vals)
                        + ")",
                        list(vals.values()),
                    )
                    counts["create"] += 1
            item(
                kind[:-1],
                d["key"],
                "conflict" if bad else "create" if counts["create"] else "skip",
                counts=counts,
                rows=bad,
            )
    return dict(items=items, owners=after, steps=steps)


class BusinessPlans:
    plan_temp_bytes = DEFAULT_PLAN_TEMP_BYTES

    @contextmanager
    def transaction(self, write=False):
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except sqlite3.Error as exc:
            db.rollback()
            conflict("Business store rejected plan: " + type(exc).__name__)
        finally:
            db.close()

    def inspect_schema(self, table):
        with self.transaction() as db:
            return structure(db, table)

    def identity(self, engine):
        if os.path.samefile(engine, self.path):
            conflict("Business and engine stores must be distinct")
        stat = os.stat(self.path)
        return digest([os.path.realpath(self.path), stat.st_dev, stat.st_ino])

    def _plan_budget(self):
        return int(getattr(self, "plan_temp_bytes", DEFAULT_PLAN_TEMP_BYTES))

    def _copy_schema(self, db, docs, owners, target):
        for s in docs["schemas"]:
            t = s["table"]
            src = db.execute("SELECT sql FROM sqlite_master WHERE lower(name)=?", (t,)).fetchone()
            if not src:
                continue
            owner = owners.get(s["key"])
            if not owner or owner["table_name"] != t or owner["physical_hash"] != fingerprint(db, t):
                conflict("Unowned or modified table")
            target.execute(src[0])
            for (sql,) in db.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type='index' AND sql IS NOT NULL",
                (t,),
            ):
                target.execute(sql)

    def _copy_for_simulation(self, db, docs, owners, budget):
        if budget <= 0:
            conflict("Business plan temporary storage budget exceeded")
        fd, path = tempfile.mkstemp(prefix="duracron-plan-", suffix=".sqlite")
        os.close(fd)
        copy = sqlite3.connect(path)
        copy.row_factory = sqlite3.Row
        try:
            self._copy_schema(db, docs, owners, copy)
            used = 0
            for s in docs["schemas"]:
                t = s["table"]
                src = db.execute("SELECT sql FROM sqlite_master WHERE lower(name)=?", (t,)).fetchone()
                if not src:
                    continue
                cols = structure(db, t)[0]
                insert = (
                    "INSERT INTO " + ident(t) + " VALUES ("
                    + ",".join("?" for _ in cols) + ")"
                )
                cursor = db.execute("SELECT * FROM " + ident(t))
                while True:
                    batch = cursor.fetchmany(1000)
                    if not batch:
                        break
                    for row in batch:
                        used += row_bytes(row)
                        if used > budget:
                            conflict("Business plan temporary storage budget exceeded")
                    copy.executemany(insert, batch)
            copy.commit()
            return copy, path
        except BaseException:
            copy.close()
            with suppress(OSError):
                os.unlink(path)
            raise

    def plan_changes(self, db, *args):
        docs, include = args[0], args[1]
        data_dependent = bool(docs["seeds"] or docs["samples"])
        copy, path = None, None
        try:
            if data_dependent:
                copy, path = self._copy_for_simulation(db, docs, args[2], self._plan_budget())
            else:
                # Schema checks do not read row values; keep only DDL and indexes.
                copy = sqlite3.connect(":memory:")
                copy.row_factory = sqlite3.Row
                self._copy_schema(db, docs, args[2], copy)
            return simulate(copy, *args)
        except (sqlite3.Error, OverflowError):
            conflict("Schema, index or row conflict")
        finally:
            if copy is not None:
                copy.close()
            if path:
                with suppress(OSError):
                    os.unlink(path)

    def lookup_receipt(self, db, op):
        row = db.execute("SELECT sql FROM sqlite_master WHERE name='dc_bundle_receipts'").fetchone()
        if not row:
            return None
        if row[0] != RECEIPTS:
            conflict("Reserved table collision")
        return db.execute("SELECT * FROM dc_bundle_receipts WHERE operation_id=?", (op,)).fetchone()

    def apply_changes(self, db, op, plan, *args):
        if self.lookup_receipt(db, op):
            conflict("Already committed")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='dc_bundle_receipts'").fetchone():
            db.execute(RECEIPTS)
        result = simulate(db, *args)
        if any(i["action"] == "conflict" for i in result["items"]):
            conflict("Selected rows changed")
        db.execute("INSERT INTO dc_bundle_receipts VALUES (?,?,?,?)", (op, plan, digest(result), time.time()))
        return result
