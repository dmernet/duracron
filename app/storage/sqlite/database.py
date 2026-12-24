"""SQLite Database wrapper (Storage Backend adapter for Engine metadata).

- WAL journal mode, busy_timeout, foreign keys ON.
- Every write runs inside an explicit ``BEGIN IMMEDIATE`` short transaction.
- A process-level re-entrant lock serialises transactions, which gives
  well-defined concurrency for the single-instance core deployment.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine

from .urls import sqlite_path_from_url
from .leases import SQLiteJobLeaseStore


class SQLiteDatabaseBackend:
    def __init__(self, url: str) -> None:
        self.leases = SQLiteJobLeaseStore()
        self.url = url
        self.path = sqlite_path_from_url(url)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.engine: Engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _on_connect(dbapi_conn, _record):  # pragma: no cover - driver callback
            cur = dbapi_conn.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA busy_timeout=10000")
                cur.execute("PRAGMA foreign_keys=ON")
            finally:
                cur.close()

    def _connect_autocommit(self) -> Connection:
        return self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """Short write transaction with BEGIN IMMEDIATE (serialised)."""
        with self._lock:
            conn = self._connect_autocommit()
            try:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                try:
                    yield conn
                except BaseException:
                    try:
                        conn.exec_driver_sql("ROLLBACK")
                    except Exception:
                        pass
                    raise
                else:
                    conn.exec_driver_sql("COMMIT")
            finally:
                conn.close()

    @contextmanager
    def read(self) -> Iterator[Connection]:
        with self._lock:
            conn = self._connect_autocommit()
            try:
                yield conn
            finally:
                conn.close()

    # --- small helpers ------------------------------------------------------
    @staticmethod
    def fetchone(conn: Connection, sql: str, params: Optional[dict] = None) -> Optional[Any]:
        row = conn.execute(text(sql), params or {}).fetchone()
        return row

    @staticmethod
    def fetchall(conn: Connection, sql: str, params: Optional[dict] = None) -> list:
        return list(conn.execute(text(sql), params or {}).fetchall())

    @staticmethod
    def execute(conn: Connection, sql: str, params: Optional[dict] = None) -> Any:
        return conn.execute(text(sql), params or {})

    def ping(self) -> bool:
        with self.read() as conn:
            conn.execute(text("SELECT 1")).fetchone()
        return True

    def create_all(self) -> None:
        from app.storage.models import metadata

        with self._lock:
            metadata.create_all(self.engine)

    def dispose(self) -> None:
        self.engine.dispose()

    def upsert_plugin_tx(self, conn, values):
        conn.execute(text(
            "INSERT INTO plugins (plugin_id,name,description,created_at,updated_at)"
            " VALUES (:pid,:name,:desc,:now,:now) ON CONFLICT(plugin_id) DO UPDATE SET"
            " name=excluded.name, description=excluded.description, updated_at=excluded.updated_at"
        ), values)
