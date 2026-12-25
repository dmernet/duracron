"""Periodic recovery / timeout watchdog for the built-in Execution Backend."""
from __future__ import annotations

import asyncio
import time
from typing import Optional

from app.core.config import Settings
from app.core.logging import get_logger, kv

logger = get_logger("recovery")


class RecoveryService:
    def __init__(self, backend: "object", settings: Settings) -> None:
        self.backend = backend
        self.settings = settings
        self._task: Optional[asyncio.Task] = None
        self._stop: Optional[asyncio.Event] = None
        self.started = False
        self.last_scan_at: Optional[float] = None
        self.scan_count = 0

    def run_once(self, *, periodic=False) -> dict:
        timed_out = self.backend.timeout_due_runs()  # type: ignore[attr-defined]
        recovered = self.backend.recover_due() if periodic else self.backend.recover_all()
        self.last_scan_at = time.time()
        self.scan_count += 1
        if timed_out or recovered:
            logger.info("recovery scan complete %s", kv({
                "timed_out_runs": timed_out, "recovered_runs": recovered,
            }))
        return {"timed_out": timed_out, "recovered": recovered}

    async def start(self) -> None:
        if self.started:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="recovery-service")
        self.started = True

    async def _loop(self) -> None:
        assert self._stop is not None
        interval = max(0.05, float(self.settings.recovery_interval_seconds or 15.0))
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set():
                break
            try:
                await asyncio.to_thread(self.run_once, periodic=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("recovery scan failed")

    async def stop(self) -> None:
        if not self.started:
            return
        assert self._stop is not None
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            self._task = None
        self.started = False

    def alive(self) -> bool:
        return self.started and self._task is not None and not self._task.done()
