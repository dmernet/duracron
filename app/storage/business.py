"""Business data access abstraction (separate from Engine metadata storage).

Built-in methods `core.db_query` / `core.db_execute` and plugins (through the
Host API) only get this controlled gateway — never a raw Engine connection.
Business data lives in its own SQLite database file (ENGINE_BUSINESS_DATABASE_URL).
"""
from __future__ import annotations

import re
import sqlite3
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Optional

from app.core.errors import EngineError, METHOD_BUSINESS_ERROR
from app.core.utils import compact_json_bytes

_QUERY_START = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
_EXECUTE_START = re.compile(r"^\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE\s+TABLE|CREATE\s+(UNIQUE\s+)?INDEX)\b", re.IGNORECASE)
_FORBIDDEN = re.compile(r"\b(ATTACH|DETACH|PRAGMA|LOAD_EXTENSION|VACUUM|REINDEX|ALTER\s+DATABASE)\b", re.IGNORECASE)


def _strip_sql(sql: str) -> str:
    s = sql.strip()
    while s.endswith(";"):
        s = s[:-1].rstrip()
    return s


class BusinessDataAccess(ABC):
    @abstractmethod
    def query(self, sql: str, params: Optional[list] = None) -> dict:
        """Run a read-only SELECT; returns {'rows': [...], 'row_count': n, 'columns': [...]}."""

    @abstractmethod
    def execute(self, sql: str, params: Optional[list] = None) -> dict:
        """Run a single write statement; returns {'row_count': n, 'last_insert_id': id}."""


from app.storage.business_plan import BusinessPlans


def protect_internal(action, first, second, db, trigger):
    if any((name or "").lower().startswith("dc_bundle_") for name in (first,second)):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class SqliteBusinessAdapter(BusinessPlans, BusinessDataAccess):
    def __init__(self, path: str) -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("SELECT 1")
            finally:
                conn.close()

    def _check_params(self, params: Optional[list]) -> list:
        if params is None:
            return []
        if not isinstance(params, (list, tuple)):
            raise EngineError(METHOD_BUSINESS_ERROR, "sql params must be an array", details=[{"field": "params"}])
        return list(params)

    def query(self, sql: str, params: Optional[list] = None) -> dict:
        return self.query_bounded(sql, params, None)

    def query_bounded(self, sql, params, budget, check_cancelled=None):
        if not isinstance(sql, str) or not sql.strip():
            raise EngineError(METHOD_BUSINESS_ERROR, "sql must be a non-empty string", details=[{"field": "sql"}])
        s = _strip_sql(sql)
        if ";" in s:
            raise EngineError(METHOD_BUSINESS_ERROR, "multiple SQL statements are not allowed", details=[{"field": "sql"}])
        if _FORBIDDEN.search(s):
            raise EngineError(METHOD_BUSINESS_ERROR, "forbidden SQL keyword", details=[{"field": "sql"}])
        if not _QUERY_START.match(s):
            raise EngineError(METHOD_BUSINESS_ERROR, "core.db_query only accepts SELECT statements", details=[{"field": "sql"}])
        args = self._check_params(params)
        with self._lock:
            conn = self._connect()
            try:
                conn.set_authorizer(protect_internal)
                cur = conn.execute(s, args)
                cols = [d[0] for d in (cur.description or [])]
                rows = []
                size = compact_json_bytes({"rows": [], "row_count": 0, "columns": cols}) if budget is not None else 0
                for row in cur:
                    if check_cancelled:
                        check_cancelled()
                    item = dict(row)
                    if budget is not None:
                        size += compact_json_bytes(item) + int(bool(rows))
                        total = size + len(str(len(rows) + 1)) - 1
                        if total > budget:
                            from app.methods.base import MethodBusinessError
                            raise MethodBusinessError("NODE_OUTPUT_TOO_LARGE", "Node output exceeds the inline output budget",
                                                      [{"size_bytes": total, "limit": budget}])
                    rows.append(item)
                return {"rows": rows, "row_count": len(rows), "columns": cols}
            except sqlite3.Error as exc:
                raise EngineError(METHOD_BUSINESS_ERROR, f"SQL query failed: {exc}", details=[{"field": "sql"}]) from exc
            finally:
                conn.close()

    def execute(self, sql: str, params: Optional[list] = None) -> dict:
        if not isinstance(sql, str) or not sql.strip():
            raise EngineError(METHOD_BUSINESS_ERROR, "sql must be a non-empty string", details=[{"field": "sql"}])
        s = _strip_sql(sql)
        if ";" in s:
            raise EngineError(METHOD_BUSINESS_ERROR, "multiple SQL statements are not allowed", details=[{"field": "sql"}])
        if _FORBIDDEN.search(s):
            raise EngineError(METHOD_BUSINESS_ERROR, "forbidden SQL keyword", details=[{"field": "sql"}])
        if not _EXECUTE_START.match(s):
            raise EngineError(METHOD_BUSINESS_ERROR, "core.db_execute accepts INSERT/UPDATE/DELETE/REPLACE/CREATE TABLE/CREATE INDEX only", details=[{"field": "sql"}])
        args = self._check_params(params)
        with self._lock:
            conn = self._connect()
            try:
                conn.set_authorizer(protect_internal)
                cur = conn.execute(s, args)
                return {"row_count": cur.rowcount, "last_insert_id": cur.lastrowid}
            except sqlite3.Error as exc:
                raise EngineError(METHOD_BUSINESS_ERROR, f"SQL execute failed: {exc}", details=[{"field": "sql"}]) from exc
            finally:
                conn.close()
