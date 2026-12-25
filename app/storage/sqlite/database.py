"""SQLite Database wrapper (Storage Backend adapter for Engine metadata).

- WAL journal mode, busy_timeout, foreign keys ON.
- Every write runs inside an explicit ``BEGIN IMMEDIATE`` short transaction.
- A process-level re-entrant lock serialises transactions, which gives
  well-defined concurrency for the single-instance core deployment.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine

from .urls import sqlite_path_from_url
from .leases import SQLiteJobLeaseStore


class SQLiteTimings:
    """Per-operation monotonic timings without SQL text or parameter values."""

    FIELDS = ("enqueue_ms", "lock_wait_ms", "connect_ms", "begin_ms", "end_ms", "total_ms")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._operations: dict[str, dict[str, float]] = {}

    def record(self, operation: str, **values: float) -> None:
        with self._lock:
            row = self._operations.setdefault(
                operation, {"count": 0, **{name: 0.0 for name in self.FIELDS}}
            )
            row["count"] += 1
            for name, value in values.items():
                row[name] = row.get(name, 0.0) + max(0.0, float(value))

    def snapshot(self) -> dict[str, dict[str, float]]:
        with self._lock:
            return {operation: dict(row) for operation, row in self._operations.items()}

    def reset(self) -> None:
        with self._lock:
            self._operations.clear()


class SQLiteDatabaseBackend:
    def __init__(self, url: str) -> None:
        self.leases = SQLiteJobLeaseStore()
        self.url = url
        self.path = sqlite_path_from_url(url)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.timings = SQLiteTimings()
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
        started = time.monotonic()
        lock_started = time.monotonic()
        with self._lock:
            acquired = time.monotonic()
            conn: Optional[Connection] = None
            connect_ms = begin_ms = end_ms = 0.0
            try:
                connect_started = time.monotonic()
                conn = self._connect_autocommit()
                connect_ms = (time.monotonic() - connect_started) * 1000
                begin_started = time.monotonic()
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                begin_ms = (time.monotonic() - begin_started) * 1000
                try:
                    retired = conn.info["retire_work"] = set()
                    yield conn
                except BaseException:
                    end_started = time.monotonic()
                    try:
                        conn.exec_driver_sql("ROLLBACK")
                    except Exception:
                        pass
                    end_ms = (time.monotonic() - end_started) * 1000
                    raise
                else:
                    end_started = time.monotonic()
                    conn.exec_driver_sql("COMMIT")
                    end_ms = (time.monotonic() - end_started) * 1000
            finally:
                if conn is not None:
                    if not conn.invalidated:
                        conn.info.pop("retire_work", None)
                    conn.close()
                finished = time.monotonic()
                self.timings.record(
                    "transaction",
                    enqueue_ms=(lock_started - started) * 1000,
                    lock_wait_ms=(acquired - lock_started) * 1000,
                    connect_ms=connect_ms,
                    begin_ms=begin_ms,
                    end_ms=end_ms,
                    total_ms=(finished - started) * 1000,
                )

        if hasattr(self,"workdirs"):
            for rid in retired:
                self.workdirs.retire((rid,))

    @contextmanager
    def read(self) -> Iterator[Connection]:
        # File-backed WAL readers share one snapshot per read unit. No writer mutex.
        started = time.monotonic()
        conn: Optional[Connection] = None
        connect_ms = begin_ms = end_ms = 0.0
        try:
            connect_started = time.monotonic()
            conn = self._connect_autocommit()
            connect_ms = (time.monotonic() - connect_started) * 1000
            begin_started = time.monotonic()
            conn.exec_driver_sql("BEGIN")
            begin_ms = (time.monotonic() - begin_started) * 1000
            try:
                yield conn
            finally:
                end_started = time.monotonic()
                conn.exec_driver_sql("ROLLBACK")
                end_ms = (time.monotonic() - end_started) * 1000
        finally:
            if conn is not None:
                conn.close()
            finished = time.monotonic()
            self.timings.record(
                "read",
                enqueue_ms=0.0,
                lock_wait_ms=0.0,
                connect_ms=connect_ms,
                begin_ms=begin_ms,
                end_ms=end_ms,
                total_ms=(finished - started) * 1000,
            )

    def timing_stats(self) -> dict[str, dict[str, float]]:
        return self.timings.snapshot()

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
        from app.storage.models import metadata, initialize_stream_budget

        with self._lock:
            metadata.create_all(self.engine)
            with self.transaction() as conn:
                if conn.exec_driver_sql("SELECT 1 FROM stream_budget WHERE id=1").first() is None:
                    initialize_stream_budget(conn)

    def dispose(self) -> None:
        self.engine.dispose()

    def upsert_plugin_tx(self, conn, values):
        conn.execute(text(
            "INSERT INTO plugins (plugin_id,name,description,created_at,updated_at)"
            " VALUES (:pid,:name,:desc,:now,:now) ON CONFLICT(plugin_id) DO UPDATE SET"
            " name=excluded.name, description=excluded.description, updated_at=excluded.updated_at"
        ), values)
